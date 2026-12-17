import sys
from pathlib import Path

import cv2
import numpy as np

MAX_X = 155.0
MAX_Y = 244.0
DRAW_SPEED = 5.0
TRAVEL_SPEED = 10.0
PEN_TIME = 0.3

MARGIN = 5.0


def load_image(path, max_side=700):
    data = np.fromfile(str(path), dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_GRAYSCALE)
    if img is None:
        raise ValueError(f"Could not open image: {path}")
    return prepare_gray(img, max_side)


def save_image(path, img):
    ok, data = cv2.imencode(Path(path).suffix or ".png", img)
    if ok:
        data.tofile(str(path))


def prepare_gray(img, max_side=700):
    h, w = img.shape
    k = max_side / max(h, w)
    if k < 1:
        img = cv2.resize(img, (int(w * k), int(h * k)), interpolation=cv2.INTER_AREA)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    return clahe.apply(img)


def style_outlines(gray, mm_per_px):
    blur = cv2.GaussianBlur(gray, (5, 5), 0)
    med = float(np.median(blur))
    edges = cv2.Canny(blur, int(max(0, 0.66 * med)), int(min(255, 1.33 * med)))

    contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)

    visited = np.zeros(edges.shape, np.uint8)
    pieces = []
    delay = 4
    for c in contours:
        pts = c[:, 0, :]
        run = []
        for i, (x, y) in enumerate(pts):
            if visited[y, x]:
                if len(run) > 1:
                    pieces.append(run)
                run = []
            else:
                run.append((x, y))
            if i >= delay:
                px, py = pts[i - delay]
                cv2.circle(visited, (int(px), int(py)), 1, 1, -1)
        if len(run) > 1:
            pieces.append(run)
        for px, py in pts[-delay:]:
            cv2.circle(visited, (int(px), int(py)), 1, 1, -1)

    min_len_px = 3.0 / mm_per_px
    paths = []
    for run in pieces:
        arr = np.array(run, np.int32).reshape(-1, 1, 2)
        if cv2.arcLength(arr, False) < min_len_px:
            continue
        approx = cv2.approxPolyDP(arr, 0.3 / mm_per_px, False)
        pts = [(float(p[0][0]), float(p[0][1])) for p in approx]
        if len(pts) >= 2:
            paths.append(pts)
    return paths


def fit_scale(w, h):
    mm_per_px = min((MAX_X - 2 * MARGIN) / w, (MAX_Y - 2 * MARGIN) / h)
    ox = (MAX_X - w * mm_per_px) / 2
    oy = (MAX_Y - h * mm_per_px) / 2
    return mm_per_px, ox, oy


def to_mm(paths, mm_per_px, ox, oy, w, h, flip_x, flip_y):
    out = []
    for p in paths:
        q = []
        for x, y in p:
            if flip_x:
                x = w - x
            if flip_y:
                y = h - y
            q.append((ox + x * mm_per_px, oy + y * mm_per_px))
        out.append(q)
    return out


def order_paths(paths):
    if not paths:
        return []
    starts = np.array([p[0] for p in paths])
    ends = np.array([p[-1] for p in paths])
    left = np.ones(len(paths), dtype=bool)
    pos = np.array([0.0, 0.0])
    result = []
    for _ in range(len(paths)):
        ds = np.where(left, np.hypot(*(starts - pos).T), np.inf)
        de = np.where(left, np.hypot(*(ends - pos).T), np.inf)
        i_s, i_e = int(ds.argmin()), int(de.argmin())
        if ds[i_s] <= de[i_e]:
            i, path = i_s, paths[i_s]
        else:
            i, path = i_e, paths[i_e][::-1]
        left[i] = False
        result.append(path)
        pos = np.array(path[-1])
    return result


def make_commands(paths):
    cmds = []
    for p in paths:
        x, y = p[0]
        cmds.append(f"G0 X{x:.2f} Y{y:.2f}")
        for x, y in p[1:]:
            cmds.append(f"G1 X{x:.2f} Y{y:.2f}")
    cmds.append("M2")
    return cmds


def stats(paths):
    draw = travel = 0.0
    pos = (0.0, 0.0)
    for p in paths:
        travel += np.hypot(p[0][0] - pos[0], p[0][1] - pos[1])
        for a, b in zip(p, p[1:]):
            draw += np.hypot(b[0] - a[0], b[1] - a[1])
        pos = p[-1]
    minutes = (draw / DRAW_SPEED + travel / TRAVEL_SPEED + len(paths) * PEN_TIME) / 60
    return draw, travel, minutes


def render_preview(paths, px_per_mm=4):
    canvas = np.full((int(MAX_Y * px_per_mm), int(MAX_X * px_per_mm)), 255, np.uint8)
    for p in paths:
        pts = [(int(x * px_per_mm), int(y * px_per_mm)) for x, y in p]
        cv2.polylines(canvas, [np.array(pts, np.int32)], False, 0, 1, cv2.LINE_AA)
    cv2.rectangle(canvas, (0, 0), (canvas.shape[1] - 1, canvas.shape[0] - 1), 180, 1)
    return canvas


def crop_to_paper(img):
    target = (MAX_X - 2 * MARGIN) / (MAX_Y - 2 * MARGIN)
    h, w = img.shape[:2]
    if w / h > target:
        new_w = int(h * target)
        x0 = (w - new_w) // 2
        return img[:, x0:x0 + new_w]
    new_h = int(w / target)
    y0 = (h - new_h) // 2
    return img[y0:y0 + new_h, :]


def make_drawing(gray, flip_x=False, flip_y=False):
    h, w = gray.shape
    mm_per_px, ox, oy = fit_scale(w, h)
    paths = style_outlines(gray, mm_per_px)
    paths = to_mm(paths, mm_per_px, ox, oy, w, h, flip_x, flip_y)
    paths = order_paths(paths)
    return paths, make_commands(paths)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("Usage: python plotter.py my_photo.jpg")
    photo = Path(sys.argv[1])
    lines, commands = make_drawing(load_image(photo))
    preview = photo.with_name(f"{photo.stem}_preview.png")
    save_image(preview, render_preview(lines))
    draw, travel, minutes = stats(lines)
    print(f"{len(lines)} lines | drawing {draw / 1000:.1f} m | about {minutes:.0f} min")
    print(f"Preview saved: {preview}")
