"""The thumbnail (1280x720 JPEG): the top picture of the blog with the title on a dark band."""
import textwrap

from PIL import Image, ImageDraw

from blogs.video import assemble

W, H = assemble.W, assemble.H


def make(job, title, out):
    by_slot, fallback = assemble._pictures(job)
    src = by_slot.get("hero") or fallback
    im = Image.open(src).convert("RGB")
    scale = max(W / im.width, H / im.height)                       # cover the frame
    im = im.resize((round(im.width * scale), round(im.height * scale)), Image.LANCZOS)
    left, top = (im.width - W) // 2, (im.height - H) // 2
    im = im.crop((left, top, left + W, top + H)).convert("RGBA")

    shade = Image.new("RGBA", (W, H), (0, 0, 0, 0))                 # a dark gradient at the bottom, so the title is readable
    d = ImageDraw.Draw(shade)
    for y in range(H // 3, H):
        d.line((0, y, W, y), fill=(0, 0, 0, int(215 * (y - H // 3) / (H - H // 3))))
    im = Image.alpha_composite(im, shade)

    size = 64
    while True:
        font = assemble._font(size, title)
        lines = textwrap.wrap(title.strip(), width=max(14, int(W * 0.88 / (size * 0.52))))[:3]
        d = ImageDraw.Draw(im)
        widest = max((d.textlength(l, font=font) for l in lines), default=0)
        if (widest <= W * 0.9 and len(lines) * size * 1.2 < H * 0.42) or size <= 36:
            break
        size -= 4
    y = H - 54 - len(lines) * int(size * 1.2)
    for line in lines:
        d.text((64 + 2, y + 2), line, font=font, fill=(0, 0, 0, 255))   # a soft shadow
        d.text((64, y), line, font=font, fill=(255, 255, 255, 255))
        y += int(size * 1.2)
    out.parent.mkdir(parents=True, exist_ok=True)
    im.convert("RGB").save(out, "JPEG", quality=88)
    return out