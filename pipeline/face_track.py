"""Dynamic face tracking for the 9:16 reframe.

Replaces the old single-median-crop with a moving crop path:

1. Sample the clip densely (~4 detections/sec, sequential decode).
2. Detect all faces per sample (Haar cascade on a downscaled frame).
3. Cluster detections across time into face *tracks*.
4. Score "who is talking" per time window via lip motion — the mean
   frame-to-frame pixel change in each face's mouth region, normalised
   by global frame motion (so camera pans don't read as speech).
5. Spot a facecam: a face track that's present most of the clip with an
   almost fixed position (streamer cam overlay). It wins ties when
   nobody's lip motion stands out.
6. Emit a smoothed crop-center path: a One Euro Filter (Casiez et al.
   2012) irons out per-sample detection jitter into a continuous pan,
   with hard cuts (standard in short-form editing) when the subject
   jumps across the frame.

Everything degrades gracefully: one static face → one keyframe →
identical behaviour to the old static crop; no faces → center crop.
"""

import math

import cv2

# ---- tuning ------------------------------------------------------------
DETECT_INTERVAL = 0.25    # seconds between detection samples
DETECT_WIDTH = 480        # downscale width for Haar detection
CLUSTER_RADIUS = 0.16     # max distance (fraction of frame width) to join a track
WINDOW = 0.8              # seconds per speaker-decision window
SWITCH_WINDOWS = 2        # windows a new speaker must win before we switch
TALK_RATIO = 1.35         # speaker motion must beat runner-up by this factor
TALK_FLOOR = 1.15         # ...and beat global frame motion by this factor
FACECAM_PRESENCE = 0.55   # fraction of samples a facecam must appear in
FACECAM_JITTER = 0.045    # max center std-dev (fraction of width) for facecam
CUT_THRESHOLD = 0.22      # center jump (fraction of width) that becomes a cut
KEYFRAME_STEP = 1 / 30    # seconds between emitted crop keyframes (~frame rate,
                          # so ffmpeg's sendcmd approximates continuous motion
                          # instead of a handful of visible jumps per second)

# One Euro Filter (Casiez, Godbout & Vogel, 2012) tuning. Adapts smoothing
# strength to speed: near-static shots get heavily filtered (kills Haar
# cascade detection jitter), genuine motion gets filtered less (avoids lag).
MIN_CUTOFF = 0.8          # Hz; lower = smoother when nearly still
BETA = 0.015              # higher = less lag on fast (but sub-cut-threshold) motion
D_CUTOFF = 1.0            # Hz; smoothing of the velocity estimate itself

_CASCADE = None


def _get_cascade():
    global _CASCADE
    if _CASCADE is None:
        path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
        _CASCADE = cv2.CascadeClassifier(path)
        if _CASCADE.empty():
            raise RuntimeError(f"Could not load Haar cascade from {path}")
    return _CASCADE


# ---- pass 1: sample the clip -------------------------------------------

def _sample(src, start, end, log):
    """Sequentially decode [start, end], detecting faces every
    DETECT_INTERVAL and measuring mouth motion against the previous frame.

    Returns (samples, w, h) where samples is a list of
    (t, [ {cx, cy, area, motion} ... ]) in original pixel coordinates.
    """
    cap = cv2.VideoCapture(str(src))
    if not cap.isOpened():
        raise RuntimeError(f"OpenCV could not open {src}")
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    scale = DETECT_WIDTH / w
    cascade = _get_cascade()

    cap.set(cv2.CAP_PROP_POS_MSEC, start * 1000.0)
    step = max(1, int(round(fps * DETECT_INTERVAL)))
    min_face = max(24, int(h * scale / 14))

    samples = []
    prev_small = None
    frame_idx = 0
    while True:
        t = start + frame_idx / fps
        if t > end:
            break
        # decode only the frames we analyse; grab() skips cheaply
        if frame_idx % step in (0, step - 1) or step == 1:
            ok, frame = cap.read()
            if not ok:
                break
            small = cv2.resize(frame, None, fx=scale, fy=scale)
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            if frame_idx % step == 0:
                faces = cascade.detectMultiScale(
                    gray, scaleFactor=1.1, minNeighbors=6,
                    minSize=(min_face, min_face),
                )
                global_motion = 0.0
                dets = []
                if prev_small is not None:
                    diff = cv2.absdiff(gray, prev_small)
                    global_motion = float(diff.mean()) + 1e-3
                    for (x, y, fw, fh) in faces:
                        # mouth region: lower third of the face box
                        my0 = y + int(fh * 0.62)
                        mouth = diff[my0: y + fh, x: x + fw]
                        m = float(mouth.mean()) / global_motion if mouth.size else 0.0
                        dets.append({
                            "cx": (x + fw / 2) / scale,
                            "cy": (y + fh / 2) / scale,
                            "area": (fw * fh) / (scale * scale),
                            "motion": m,
                        })
                else:
                    for (x, y, fw, fh) in faces:
                        dets.append({
                            "cx": (x + fw / 2) / scale,
                            "cy": (y + fh / 2) / scale,
                            "area": (fw * fh) / (scale * scale),
                            "motion": 0.0,
                        })
                samples.append((t, dets))
                prev_small = None
            else:
                prev_small = gray  # the frame right before the next detection
        else:
            if not cap.grab():
                break
        frame_idx += 1

    cap.release()
    return samples, w, h


# ---- pass 2: cluster detections into face tracks ------------------------

def _cluster(samples, w):
    """Greedy online clustering by center distance. Returns a list of
    tracks: {"points": [(t, cx, cy, area, motion)], "cx": run-avg, ...}."""
    tracks = []
    radius = CLUSTER_RADIUS * w
    for t, dets in samples:
        for d in dets:
            # match against each track's LAST position so a face in motion
            # stays one track instead of shedding new ones as it moves
            best, best_dist = None, radius
            for tr in tracks:
                lt, lx, ly = tr["points"][-1][0], tr["points"][-1][1], tr["points"][-1][2]
                if t - lt > 2.5:  # track went stale; don't teleport it
                    continue
                dist = ((lx - d["cx"]) ** 2 + (ly - d["cy"]) ** 2) ** 0.5
                if dist < best_dist:
                    best, best_dist = tr, dist
            if best is None:
                best = {"points": []}
                tracks.append(best)
            best["points"].append((t, d["cx"], d["cy"], d["area"], d["motion"]))
    return [tr for tr in tracks if len(tr["points"]) >= 2]


def _annotate(tracks, n_samples, w):
    """Compute presence, positional jitter, mean area; flag the facecam."""
    for tr in tracks:
        pts = tr["points"]
        xs = [p[1] for p in pts]
        ys = [p[2] for p in pts]
        mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
        var = sum((x - mx) ** 2 + (y - my) ** 2 for x, y in zip(xs, ys)) / len(pts)
        tr["presence"] = len(pts) / max(n_samples, 1)
        tr["jitter"] = (var ** 0.5) / w
        tr["mean_area"] = sum(p[3] for p in pts) / len(pts)
        tr["is_facecam"] = (
            tr["presence"] >= FACECAM_PRESENCE and tr["jitter"] <= FACECAM_JITTER
        )
    return tracks


# ---- pass 3: pick a target per window -----------------------------------

def _median_center_in(tr, t0, t1):
    pts = [p for p in tr["points"] if t0 <= p[0] < t1]
    if not pts:
        return None
    xs = sorted(p[1] for p in pts)
    ys = sorted(p[2] for p in pts)
    return xs[len(xs) // 2], ys[len(ys) // 2]


def _motion_in(tr, t0, t1):
    vals = [p[4] for p in tr["points"] if t0 <= p[0] < t1]
    return sum(vals) / len(vals) if vals else 0.0


def _choose_targets(tracks, start, end, log):
    """One (time, track) decision per WINDOW, with switching hysteresis."""
    if not tracks:
        return []

    # facecam = smallest stable ever-present face (overlay boxes are small);
    # a lone fullscreen talking head also lands here, which is fine
    candidates = [tr for tr in tracks if tr["is_facecam"]]
    facecam = min(candidates, key=lambda tr: tr["mean_area"]) if candidates else None
    # default subject: facecam if there is one, else the biggest face
    default = facecam or max(tracks, key=lambda tr: tr["mean_area"] * tr["presence"])

    decisions = []
    current = default
    pending, pending_count = None, 0
    t = start
    while t < end:
        t1 = min(t + WINDOW, end)
        scored = []
        for tr in tracks:
            if _median_center_in(tr, t, t1) is None:
                continue
            scored.append((_motion_in(tr, t, t1), tr))
        scored.sort(key=lambda s: -s[0])

        winner = None
        if scored:
            best_m, best_tr = scored[0]
            runner_m = scored[1][0] if len(scored) > 1 else 0.0
            # talking = clearly more lip motion than the other faces AND
            # more motion in the mouth than the frame average
            if best_m > TALK_FLOOR and (len(scored) == 1 or best_m > runner_m * TALK_RATIO):
                winner = best_tr

        target = winner or (current if _median_center_in(current, t, t1) else default)

        # first window: trust its winner immediately — no history to defend
        if not decisions and winner is not None:
            current = winner
        # hysteresis: a new speaker must win SWITCH_WINDOWS in a row
        elif target is not current:
            if target is pending:
                pending_count += 1
            else:
                pending, pending_count = target, 1
            if pending_count >= SWITCH_WINDOWS:
                current = target
                pending, pending_count = None, 0
        else:
            pending, pending_count = None, 0

        decisions.append((t, current))
        t = t1
    return decisions


# ---- pass 4: build the smoothed crop-center path ------------------------

def _smoothing_factor(t_e, cutoff):
    r = 2 * math.pi * cutoff * t_e
    return r / (r + 1)


class _OneEuroFilter:
    """Low-pass filter whose cutoff frequency rises with signal speed, so
    it kills jitter when (near-)still but doesn't lag behind real motion."""

    def __init__(self, x0, min_cutoff=MIN_CUTOFF, beta=BETA, d_cutoff=D_CUTOFF):
        self.min_cutoff = min_cutoff
        self.beta = beta
        self.d_cutoff = d_cutoff
        self.x_prev = x0
        self.dx_prev = 0.0

    def reset(self, x0):
        self.x_prev = x0
        self.dx_prev = 0.0

    def __call__(self, t_e, x):
        if t_e <= 0:
            return self.x_prev
        a_d = _smoothing_factor(t_e, self.d_cutoff)
        dx = (x - self.x_prev) / t_e
        dx_hat = self.dx_prev + a_d * (dx - self.dx_prev)
        cutoff = self.min_cutoff + self.beta * abs(dx_hat)
        a = _smoothing_factor(t_e, cutoff)
        x_hat = self.x_prev + a * (x - self.x_prev)
        self.x_prev, self.dx_prev = x_hat, dx_hat
        return x_hat


def _build_path(decisions, start, end, w):
    """Keyframes every KEYFRAME_STEP: One-Euro-filtered pans, hard cuts
    for big jumps. Returns [(t_rel, cx, cy)] with t relative to the clip."""
    if not decisions:
        return []

    def center_at(tr, t):
        c = (_median_center_in(tr, t - WINDOW, t + WINDOW)
             or _median_center_in(tr, start, end))
        return c

    keyframes = []
    t = start
    cx, cy = None, None
    fx = fy = None
    prev_t = t
    di = 0
    while t <= end:
        while di + 1 < len(decisions) and decisions[di + 1][0] <= t:
            di += 1
        tr = decisions[di][1]
        c = center_at(tr, t)
        if c is not None:
            tx, ty = c
            if cx is None or abs(tx - cx) > CUT_THRESHOLD * w:
                cx, cy = tx, ty                     # hard cut
                if fx is None:
                    fx, fy = _OneEuroFilter(cx), _OneEuroFilter(cy)
                else:
                    fx.reset(cx)
                    fy.reset(cy)
            else:                                   # smooth pan
                cx = fx(t - prev_t, tx)
                cy = fy(t - prev_t, ty)
            keyframes.append((t - start, cx, cy))
        prev_t = t
        t += KEYFRAME_STEP

    # collapse near-identical consecutive keyframes (static face → 1 kf)
    slim = []
    for kf in keyframes:
        if slim and abs(kf[1] - slim[-1][1]) < 2 and abs(kf[2] - slim[-1][2]) < 2:
            continue
        slim.append(kf)
    return slim


# ---- public API ----------------------------------------------------------

def build_crop_path(src, start, end, log=print):
    """Analyse [start, end] of src and return (keyframes, w, h, info).

    keyframes: [(t_rel_seconds, cx, cy)] crop centers in source pixels.
    Empty list = no faces found (caller should center-crop).
    """
    log("  Tracking faces (scanning clip)...")
    samples, w, h = _sample(src, start, end, log)
    tracks = _annotate(_cluster(samples, w), len(samples), w)

    if not tracks:
        log("  No faces detected — using center crop.")
        return [], w, h, {"tracks": 0, "facecam": False}

    decisions = _choose_targets(tracks, start, end, log)
    keyframes = _build_path(decisions, start, end, w)

    n_switches = sum(
        1 for a, b in zip(decisions, decisions[1:]) if a[1] is not b[1]
    )
    info = {
        "tracks": len(tracks),
        "facecam": any(tr["is_facecam"] for tr in tracks),
        "switches": n_switches,
        "keyframes": len(keyframes),
    }
    log(f"  Faces: {info['tracks']} track(s)"
        f"{' incl. facecam' if info['facecam'] else ''}, "
        f"{n_switches} speaker switch(es), {len(keyframes)} crop keyframe(s).")
    return keyframes, w, h, info
