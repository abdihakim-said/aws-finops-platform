#!/usr/bin/env python3
"""Generate the v3 dark-glow architecture GIFs in the same 960x540 style as v2."""

from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

W, H = 960, 540
FRAMES = 48
DURATION_MS = 100
OUT = Path(__file__).resolve().parent

BG = (4, 10, 24)
PANEL = (8, 22, 48)
CYAN = (56, 189, 248)
ORANGE = (249, 115, 22)
GREEN = (34, 197, 94)
AMBER = (245, 158, 11)
PURPLE = (168, 85, 247)
RED = (239, 68, 68)
WHITE = (241, 245, 249)
MUTED = (148, 163, 184)
LINE = (71, 85, 105)

FONT_REG = "/usr/share/fonts/truetype/macos/Inter-Regular.ttf"
FONT_MED = "/usr/share/fonts/truetype/macos/Inter-Medium.ttf"
FONT_BOLD = "/usr/share/fonts/truetype/macos/Inter-Bold.ttf"


def font(path: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(path, size)


F_TITLE = font(FONT_BOLD, 20)
F_PART = font(FONT_MED, 11)
F_CLOUD = font(FONT_BOLD, 16)
F_LABEL = font(FONT_MED, 12)
F_SMALL = font(FONT_REG, 11)
F_BADGE = font(FONT_BOLD, 9)
F_FOOT = font(FONT_REG, 11)


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def pulse(frame: int, speed: float = 0.18) -> float:
    return 0.55 + 0.45 * (0.5 + 0.5 * math.sin(frame * speed))


def rounded(draw: ImageDraw.ImageDraw, box, fill, outline=None, width=1, radius=10):
    draw.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=width)


def glow_rect(base: Image.Image, box, color, radius=12, strength=90):
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay)
    x0, y0, x1, y1 = box
    d.rounded_rectangle((x0 - 6, y0 - 6, x1 + 6, y1 + 6), radius=radius, fill=(*color, strength))
    overlay = overlay.filter(ImageFilter.GaussianBlur(8))
    base.alpha_composite(overlay)


def dashed_round(draw: ImageDraw.ImageDraw, box, color, radius=16, dash=8, gap=6, width=2):
    x0, y0, x1, y1 = box
    # Approximate a dashed rounded rect with line segments along the edges.
    def dash_line(p1, p2):
        xA, yA = p1
        xB, yB = p2
        length = math.hypot(xB - xA, yB - yA)
        if length == 0:
            return
        dx, dy = (xB - xA) / length, (yB - yA) / length
        dist = 0
        while dist < length:
            end = min(dist + dash, length)
            draw.line((xA + dx * dist, yA + dy * dist, xA + dx * end, yA + dy * end), fill=color, width=width)
            dist += dash + gap

    dash_line((x0 + radius, y0), (x1 - radius, y0))
    dash_line((x1, y0 + radius), (x1, y1 - radius))
    dash_line((x1 - radius, y1), (x0 + radius, y1))
    dash_line((x0, y1 - radius), (x0, y0 + radius))


def arrow(draw: ImageDraw.ImageDraw, start, end, color=LINE, width=2):
    draw.line((start, end), fill=color, width=width)
    ang = math.atan2(end[1] - start[1], end[0] - start[0])
    size = 7
    left = (end[0] - size * math.cos(ang - 0.4), end[1] - size * math.sin(ang - 0.4))
    right = (end[0] - size * math.cos(ang + 0.4), end[1] - size * math.sin(ang + 0.4))
    draw.polygon([end, left, right], fill=color)


def packet(draw: ImageDraw.ImageDraw, start, end, t: float, color=CYAN):
    x = lerp(start[0], end[0], t)
    y = lerp(start[1], end[1], t)
    draw.ellipse((x - 5, y - 5, x + 5, y + 5), fill=color)


def icon(draw: ImageDraw.ImageDraw, xy, color, glyph: str, size=42):
    x, y = xy
    rounded(draw, (x, y, x + size, y + size), color, radius=10)
    tw = draw.textlength(glyph, font=F_LABEL)
    draw.text((x + (size - tw) / 2, y + 13), glyph, font=F_LABEL, fill=WHITE)


def badge(draw: ImageDraw.ImageDraw, xy, text, color):
    x, y = xy
    tw = draw.textlength(text, font=F_BADGE)
    rounded(draw, (x, y, x + tw + 12, y + 16), (8, 16, 32), outline=color, width=1, radius=8)
    draw.text((x + 6, y + 3), text, font=F_BADGE, fill=color)


def header(draw: ImageDraw.ImageDraw, cloud: str, part: str, title: str, accent):
    rounded(draw, (18, 16, 58, 56), WHITE, radius=8)
    draw.text((24, 28), cloud[:3].upper(), font=F_BADGE, fill=(15, 23, 42))
    draw.text((68, 26), cloud, font=F_CLOUD, fill=WHITE)
    pw = draw.textlength(part, font=F_PART)
    draw.text((W - 24 - pw, 18), part, font=F_PART, fill=CYAN)
    tw = draw.textlength(title, font=F_TITLE)
    draw.text((W - 24 - tw, 34), title, font=F_TITLE, fill=WHITE)
    draw.text((W - 130, H - 28), "Abdihakim Said", font=F_FOOT, fill=MUTED)
    draw.rounded_rectangle((8, 8, W - 9, H - 9), radius=14, outline=(30, 41, 59), width=2)
    _ = accent


def new_canvas() -> Image.Image:
    img = Image.new("RGBA", (W, H), (*BG, 255))
    # subtle vignette dots
    d = ImageDraw.Draw(img)
    for i in range(0, W, 28):
        for j in range(70, H - 20, 28):
            d.point((i, j), fill=(12, 24, 48, 255))
    return img


def save_gif(frames: list[Image.Image], name: str):
    converted = [f.convert("P", palette=Image.Palette.ADAPTIVE, colors=128) for f in frames]
    path = OUT / name
    converted[0].save(
        path,
        save_all=True,
        append_images=converted[1:],
        duration=DURATION_MS,
        loop=0,
        optimize=True,
        disposal=2,
    )
    print(f"wrote {path.name} ({path.stat().st_size} bytes)")


def res(glyph, name, state, color, badge, badge_color, fade=False):
    item = {
        "glyph": glyph, "name": name, "state": state, "color": color,
        "badge": badge, "badge_color": badge_color,
    }
    if fade:
        item["fade"] = True
    return item


def travel(frame: int, start_f: int, end_f: int) -> float:
    if frame <= start_f:
        return 0.0
    if frame >= end_f:
        return 1.0
    return (frame - start_f) / (end_f - start_f)


def scene_pipeline(frame: int, cloud: str, part: str, title: str, steps: list[tuple[str, str, tuple]],
                   note: str) -> Image.Image:
    img = new_canvas()
    d = ImageDraw.Draw(img)
    header(d, cloud, part, title, CYAN)
    dashed_round(d, (40, 90, 920, 470), CYAN)
    d.text((360, 104), note, font=F_SMALL, fill=MUTED)
    n = len(steps)
    xs = [90 + i * (780 / max(n - 1, 1)) for i in range(n)]
    y = 250
    t = travel(frame, 4, 40)
    for i, (glyph, label, color) in enumerate(steps):
        x = int(xs[i])
        if i / max(n - 1, 1) <= t + 0.02:
            glow_rect(img, (x, y, x + 48, y + 48), color, strength=int(70 * pulse(frame)))
            d = ImageDraw.Draw(img)
        icon(d, (x, y), color, glyph)
        tw = d.textlength(label, font=F_SMALL)
        d.text((x + 24 - tw / 2, y + 58), label, font=F_SMALL, fill=WHITE)
        if i < n - 1:
            arrow(d, (x + 54, y + 24), (int(xs[i + 1]) - 8, y + 24), LINE)
    # moving packet
    if n > 1:
        seg = t * (n - 1)
        i = min(int(seg), n - 2)
        local = seg - i
        packet(d, (int(xs[i]) + 54, y + 24), (int(xs[i + 1]) - 8, y + 24), local)
    return img


def scene_resources(frame: int, cloud: str, part: str, title: str, region: str,
                    resources: list[dict], report_only: bool) -> Image.Image:
    img = new_canvas()
    d = ImageDraw.Draw(img)
    header(d, cloud, part, title, CYAN)
    # left rail
    icon(d, (48, 150), ORANGE, "GO")
    d.text((40, 200), "CLI scan", font=F_SMALL, fill=WHITE)
    d.text((36, 216), "read-only", font=F_SMALL, fill=MUTED)
    icon(d, (48, 280), GREEN, "PL")
    d.text((42, 330), "plan.json", font=F_SMALL, fill=WHITE)
    arrow(d, (72, 198), (72, 274), LINE)
    if report_only:
        icon(d, (48, 390), PURPLE, "HM")
        d.text((36, 440), "Human decides", font=F_SMALL, fill=WHITE)
        arrow(d, (72, 334), (72, 384), LINE)
    else:
        icon(d, (48, 390), ORANGE, "AP")
        d.text((40, 440), "Live re-check", font=F_SMALL, fill=WHITE)
        arrow(d, (72, 334), (72, 384), LINE)

    dashed_round(d, (170, 90, 930, 490), CYAN)
    rw = d.textlength(region, font=F_SMALL)
    d.text((550 - rw / 2, 104), region, font=F_SMALL, fill=MUTED)

    t = travel(frame, 6, 36)
    packet(d, (96, 174), (200, 174), t)

    n = len(resources)
    span = 700
    for i, res in enumerate(resources):
        x = 210 + int(i * (span / max(n, 1)))
        y = 200
        color = res["color"]
        visible = t > (i / max(n, 1)) * 0.7
        if not visible:
            continue
        glow_rect(img, (x, y, x + 52, y + 52), color, strength=int(50 + 40 * pulse(frame + i)))
        d = ImageDraw.Draw(img)
        icon(d, (x, y), color, res["glyph"], size=52)
        if res.get("badge"):
            badge(d, (x - 6, y - 22), res["badge"], res.get("badge_color", AMBER))
        tw = d.textlength(res["name"], font=F_SMALL)
        d.text((x + 26 - tw / 2, y + 62), res["name"], font=F_SMALL, fill=WHITE)
        d.text((x + 26 - d.textlength(res["state"], font=F_SMALL) / 2, y + 78),
               res["state"], font=F_SMALL, fill=MUTED)
        if res.get("fade") and frame > 34:
            # dim actionable waste late in the loop
            overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
            od = ImageDraw.Draw(overlay)
            alpha = min(160, (frame - 34) * 12)
            od.rounded_rectangle((x, y, x + 52, y + 52), radius=10, fill=(4, 10, 24, alpha))
            img.alpha_composite(overlay)
    return img


def build_all():
    jobs = []

    def add_pipeline(name, cloud, part, title, steps, note):
        frames = [scene_pipeline(f, cloud, part, title, steps, note) for f in range(FRAMES)]
        jobs.append((frames, name))

    def add_resources(name, cloud, part, title, region, resources, report_only=False):
        frames = [scene_resources(f, cloud, part, title, region, resources, report_only)
                  for f in range(FRAMES)]
        jobs.append((frames, name))

    add_pipeline(
        "10-v3-safety-model.gif", "Multi-cloud", "PART 10 / 23  ·  V3 SAFETY MODEL",
        "Scan, Digest, Approval, Live Re-check",
        [("SC", "Scan", ORANGE), ("DG", "Digest", GREEN), ("HM", "Approver", CYAN),
         ("RC", "Re-check", CYAN), ("AP", "Apply", ORANGE)],
        "AI review is optional and never sits on this path",
    )
    add_pipeline(
        "11-multicloud-provider-layer.gif", "Multi-cloud", "PART 11 / 23  ·  PROVIDER LAYER",
        "One Plan Model, Three Clouds",
        [("AWS", "AWS", ORANGE), ("AZ", "Azure", CYAN), ("GCP", "GCP", GREEN),
         ("PL", "Plan", GREEN), ("AI", "Explain", PURPLE)],
        "Mock clients keep the demo and tests offline",
    )
    add_resources(
        "12-azure-unattached-public-ips.gif", "Azure", "PART 12 / 23  ·  AZURE FINOPS",
        "Unattached Public IPs", "Resource group · Public IP addresses",
        [
            res("IP", "nat-pip", "NAT gateway", GREEN, "IN USE", GREEN),
            res("IP", "idle-pip", "Unattached", AMBER, "IDLE", AMBER, fade=True),
            res("IP", "keep-pip", "finops:keep", CYAN, "KEEP", CYAN),
            res("IP", "vm-pip", "On NIC", GREEN, "IN USE", GREEN),
        ],
    )
    add_resources(
        "13-azure-orphaned-snapshots.gif", "Azure", "PART 13 / 23  ·  AZURE FINOPS",
        "Orphaned Disk Snapshots", "Snapshots older than 30 days",
        [
            res("SN", "ami-snap", "Image source", GREEN, "KEEP", GREEN),
            res("SN", "orphan", "Disk gone", AMBER, "ORPHAN", AMBER, fade=True),
            res("SN", "copy", "Copied snap", CYAN, "COPY", CYAN),
            res("SN", "import", "Blob import", CYAN, "IMPORT", CYAN),
        ],
    )
    add_resources(
        "14-azure-unattached-disks.gif", "Azure", "PART 14 / 23  ·  REPORT ONLY",
        "Unattached Managed Disks (>7 Days)", "Managed disks",
        [
            res("DK", "os-disk", "Attached", GREEN, "HEALTHY", GREEN),
            res("DK", "old-disk", "Unattached 10d", AMBER, "REPORT", AMBER),
            res("DK", "new-disk", "Unattached 1d", CYAN, "YOUNG", CYAN),
        ],
        report_only=True,
    )
    add_resources(
        "15-azure-idle-load-balancers.gif", "Azure", "PART 15 / 23  ·  REPORT ONLY",
        "Idle Load Balancers (14-Day Window)", "Load balancers and Azure Monitor",
        [
            res("LB", "prod-lb", "Traffic seen", GREEN, "ACTIVE", GREEN),
            res("LB", "old-lb", "Zero 14d", AMBER, "IDLE", AMBER),
            res("LB", "quiet-lb", "No metrics", CYAN, "UNKNOWN", CYAN),
        ],
        report_only=True,
    )
    add_resources(
        "16-azure-idle-ml-gpu.gif", "Azure", "PART 16 / 23  ·  REPORT ONLY",
        "Idle Azure ML Compute and GPU VMs", "Azure ML and GPU virtual machines",
        [
            res("ML", "train-cluster", "Utilised", GREEN, "ACTIVE", GREEN),
            res("GPU", "gpu-vm", "Zero 14d", AMBER, "IDLE", AMBER),
            res("ML", "ml-fail", "API unknown", CYAN, "UNKNOWN", CYAN),
        ],
        report_only=True,
    )
    add_resources(
        "17-gcp-unused-static-ips.gif", "Google Cloud", "PART 17 / 23  ·  GCP FINOPS",
        "Unused Static External IPs", "VPC · Regional addresses",
        [
            res("IP", "ext-idle", "EXTERNAL unused", AMBER, "IDLE", AMBER, fade=True),
            res("IP", "internal", "INTERNAL", GREEN, "KEEP", GREEN),
            res("IP", "kept", "finops-keep", CYAN, "KEEP", CYAN),
            res("IP", "in-use", "Attached", GREEN, "IN USE", GREEN),
        ],
    )
    add_resources(
        "18-gcp-orphaned-snapshots.gif", "Google Cloud", "PART 18 / 23  ·  GCP FINOPS",
        "Orphaned Disk Snapshots", "Project-wide disk lookup",
        [
            res("SN", "image-snap", "Image source", GREEN, "KEEP", GREEN),
            res("SN", "orphan", "Disk gone", AMBER, "ORPHAN", AMBER, fade=True),
            res("SN", "other-region", "Disk elsewhere", CYAN, "FOUND", CYAN),
        ],
    )
    add_resources(
        "19-gcp-unattached-disks.gif", "Google Cloud", "PART 19 / 23  ·  REPORT ONLY",
        "Unattached Persistent Disks (>7 Days)", "Zonal and regional persistent disks",
        [
            res("DK", "boot-disk", "Attached", GREEN, "HEALTHY", GREEN),
            res("DK", "pd-old", "Unattached 9d", AMBER, "REPORT", AMBER),
            res("DK", "regional", "Other region", CYAN, "SCOPED", CYAN),
        ],
        report_only=True,
    )
    add_resources(
        "20-gcp-idle-load-balancers.gif", "Google Cloud", "PART 20 / 23  ·  REPORT ONLY",
        "Idle Cloud Load Balancers", "HTTP/HTTPS forwarding rules",
        [
            res("LB", "prod-https", "Requests seen", GREEN, "ACTIVE", GREEN),
            res("LB", "idle-https", "Zero 14d", AMBER, "IDLE", AMBER),
            res("LB", "no-metrics", "Empty series", CYAN, "UNKNOWN", CYAN),
        ],
        report_only=True,
    )
    add_resources(
        "21-idle-sagemaker-endpoints.gif", "AWS Cloud", "PART 21 / 23  ·  AWS FINOPS (REPORT ONLY)",
        "Idle SageMaker Endpoints (14-Day Window)", "SageMaker · Invocations by endpoint and variant",
        [
            res("SM", "prod-endpoint", "Invocations", GREEN, "ACTIVE", GREEN),
            res("SM", "idle-endpoint", "Zero 14d", AMBER, "IDLE", AMBER),
            res("SM", "no-metrics", "Missing data", CYAN, "UNKNOWN", CYAN),
        ],
        report_only=True,
    )
    add_resources(
        "22-gcp-idle-ai-gpu.gif", "Google Cloud", "PART 22 / 23  ·  REPORT ONLY",
        "Idle Vertex AI and GPU Instances", "Vertex endpoints and GPU VMs",
        [
            res("AI", "prod-endpoint", "Requests", GREEN, "ACTIVE", GREEN),
            res("GPU", "gpu-vm", "Zero 14d", AMBER, "IDLE", AMBER),
            res("AI", "no-metrics", "Unknown", CYAN, "UNKNOWN", CYAN),
        ],
        report_only=True,
    )
    add_pipeline(
        "23-ai-plan-reviewer.gif", "Multi-cloud", "PART 23 / 23  ·  OPTIONAL AI REVIEW",
        "Digest First, Advisory Only",
        [("PL", "plan.json", GREEN), ("DG", "Digest", CYAN), ("AI", "Explain", PURPLE),
         ("HM", "Human", CYAN), ("AP", "Apply gate", ORANGE)],
        "The reviewer never approves, applies, or skips the live re-check",
    )

    for frames, name in jobs:
        save_gif(frames, name)


if __name__ == "__main__":
    build_all()
