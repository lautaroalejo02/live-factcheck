"""Make a stand-in "speaker at a lectern" clip from the synthetic sample, to check framing.

The test pattern from `make_sample.py` cannot show whether a crop cuts a head.
This draws the neutral vector stand-in of `design/tiktok-v2.html` at source
resolution, centered at a lectern, with the mouth moving while the sample's
transcript says someone is talking, and muxes the sample's audio under it.
No face, voice or person is real.

Writes into OUT (default clip/samples/out/), next to the sample:
  speaker-horizontal.mp4  1280x720, eyes at about (640, 207)
  speaker-vertical.mp4    720x1280, eyes at about (360, 380)

Usage: python clip/samples/make_speaker.py [OUT]   (run make_sample.py first)
Needs Chrome and ffmpeg, like render.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from factclip.chrome import Chrome

PAGE = """<!doctype html><meta charset="utf-8">
<style>html,body{margin:0;background:#000;overflow:hidden}canvas{display:block}</style>
<canvas></canvas>
<script>
'use strict';
const cv=document.querySelector('canvas'),c=cv.getContext('2d');
function group(x,y,k,fn){c.save();c.translate(x,y);c.scale(k,k);fn();c.restore()}
function box(x,y,w,h,color,r=0){c.fillStyle=color;c.beginPath();c.roundRect(x,y,w,h,r);c.fill()}
function path(d,color,width=0){const p=new Path2D(d);if(width){c.lineWidth=width;c.strokeStyle=color;c.stroke(p)}else{c.fillStyle=color;c.fill(p)}}
function oval(x,y,a,b,color){c.fillStyle=color;c.beginPath();c.ellipse(x,y,a,b,0,0,Math.PI*2);c.fill()}
function gradient(x,y,u,v,stops){const g=c.createLinearGradient(x,y,u,v);stops.forEach(([a,b])=>g.addColorStop(a,b));return g}
let W,H,wide,eyeX,eyeY,talk=[];
window.setup=(o)=>{({W,H,wide,eyeX,eyeY,talk}=o);cv.width=W;cv.height=H;c.lineJoin=c.lineCap='round';return true};
window.draw=(f)=>{
 const t=f/30,speaking=talk.some(([a,b])=>t>=a&&t<b);
 box(0,0,W,H,gradient(0,0,W,H,[[0,'#372d2a'],[.46,'#cb9873'],[1,'#6f483a']]));
 for(let i=0;i<W;i+=wide?48:118)box(i,0,wide?46:114,H,gradient(i,0,i+(wide?46:114),0,[[0,'#160f163d'],[.18,'#ffe6b72a'],[1,'#351e1830']]));
 group(eyeX,eyeY,wide?.36:.57,()=>{
  path('M-550 1500L-465 617Q-457 393 -344 344L-110 244H110L346 348Q436 375 458 587L574 1500Z','#303331');
  path('M-112 241L6 827L120 240Z','#f6efe1');
  path('M-114 240L-260 408L-187 424L-235 478L6 827ZM120 239L269 405L188 426L245 472L6 827Z','#484a47');
  path('M-90 130V269L0 347L91 259V137Z','#ae7156');
  path('M-121 239L-9 340L-89 420ZM117 237L0 340L83 422Z','#ddd8cf');
  group(7*Math.sin(f/33),4*Math.cos(f/17),1,()=>{
   c.rotate(.022*Math.sin(f/28));
   for(const x of [-162,162])oval(x,36,31,60,'#c78764');
   path('M-167 -83Q-155 -237 -7 -230Q152 -229 168 -99L143 100Q124 163 42 211Q0 228 -48 208Q-132 158 -144 99Z',gradient(-159,0,158,0,[[0,'#b37254'],[.39,'#dfa680'],[1,'#fac9a0']]));
   path('M-165 15Q-225 -187 -132 -223Q-81 -293 61 -261Q202 -239 173 -59L152 23L124 -128Q21 -89 -122 -134Z','#37332e');
   path('M-150 -167Q-90 -262 103 -216Q-57 -224 -150 -167','#64594c');
   path('M-107 -33L-50 -38M46 -38L104 -33','#594236',13);
   for(const x of [-76,76])oval(x,1,12,9,'#332e29');
   path('M0 -3L-15 66L16 66','#a66b51',8);
   oval(0,121,45,speaking?7+11*Math.abs(Math.sin(.41*f)):5,'#7f493d');
  });
  for(const dir of [-1,1]){c.save();c.scale(dir,1);path('M336 763L187 405','#171916',15);path('M202 440L166 352','#242523',55);path('M201 439L198 431','#797a70',55);c.restore()}
  box(-800,735,1600,1000,'#754f3b');box(-800,735,1600,24,'#b0805a');
  for(let i=-800;i<800;i+=35)box(i,759,5,1000,'#573524');
 });
 return f;
};
</script>"""

WORKERS = 6


def render(out: Path, name: str, size: tuple[int, int], eyes: tuple[int, int], audio: Path, talk: list[list[float]], frames: int) -> Path:
    w, h = size
    target = out / f"speaker-{name}.mp4"
    with tempfile.TemporaryDirectory(prefix="factclip-speaker-") as tmp:
        page = Path(tmp) / "speaker.html"
        page.write_text(PAGE, encoding="utf-8")
        setup = json.dumps({"W": w, "H": h, "wide": w > h, "eyeX": eyes[0], "eyeY": eyes[1], "talk": talk})

        def work(indexes: list[int]) -> None:
            with Chrome(w, h) as chrome:
                chrome.send("Page.navigate", {"url": page.as_uri()})
                for _ in range(200):
                    if chrome.evaluate("typeof window.draw") == "function":
                        break
                chrome.evaluate(f"setup({setup})")
                for index in indexes:
                    chrome.evaluate(f"draw({index})")
                    chrome.screenshot(Path(tmp) / f"{index:06d}.png")

        chunks = [list(range(frames))[i::WORKERS] for i in range(WORKERS)]
        with ThreadPoolExecutor(WORKERS) as pool:
            list(pool.map(work, chunks))
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-framerate", "30", "-i", str(Path(tmp) / "%06d.png"), "-i", str(audio),
             "-map", "0:v", "-map", "1:a", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "copy", "-shortest", str(target)],
            check=True,
        )
    return target


def main() -> int:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name("out")
    transcript = json.loads((out / "transcript.json").read_text(encoding="utf-8"))
    talk = [[turn["start_ms"] / 1000, turn["end_ms"] / 1000] for turn in transcript["turns"]]
    audio = out / "horizontal.mp4"
    duration = float(subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(audio)],
        check=True, capture_output=True, text=True,
    ).stdout)
    frames = round(duration * 30)
    for name, size, eyes in (("horizontal", (1280, 720), (640, 207)), ("vertical", (720, 1280), (360, 380))):
        print(f"wrote {render(out, name, size, eyes, audio, talk, frames)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
