"""Render folded py-spy samples. Width = inclusive samples, leaf = own samples."""
from pathlib import Path
from collections import Counter
from html import escape
from PIL import Image,ImageDraw,ImageFont
import csv
import sys

out=Path(sys.argv[1]) if len(sys.argv)>1 else Path('artifacts/stage2')
def in_summary(frame):
    function, _, location = frame.partition(' (')
    return function == 'summary' and '/app/main.py:' in '/' + location.replace('\\', '/')
stacks=[(a.split(';'),int(n)) for a,n in (l.rsplit(' ',1) for l in (out/'profile.txt').read_text().splitlines())]
total=sum(n for _,n in stacks); prefix=Counter(); own=Counter();incl=Counter()
for frames,n in stacks:
 for j in range(len(frames)):prefix[tuple(frames[:j+1])]+=n
 if any(in_summary(f) for f in frames):
  own[frames[-1]]+=n
  for f in set(frames):incl[f]+=n
if not own:
 raise ValueError(f"No samples from app/main.py:summary in {out/'profile.txt'}")
with (out/'functions.csv').open('w',encoding='utf-8-sig',newline='') as f:
 w=csv.writer(f);w.writerow(['frame','self','inclusive','all_samples'])
 for frame,count in own.most_common():w.writerow([frame,count,incl[frame],total])
W=1550; h=24;H=(max(map(len,prefix))+1)*h
svg=[f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}"><rect width="100%" height="100%" fill="white"/>']
def draw(parent,start):
 for path in sorted(k for k in prefix if len(k)==len(parent)+1 and k[:-1]==parent):
  width=prefix[path]*W/total;y=H-len(path)*h;frame=path[-1];color=f'rgb(248,{130+sum(map(ord,frame))%85},75)'
  svg.append(f'<g><title>{escape(frame)}: {prefix[path]} / {total}</title><rect x="{start:.3f}" y="{y}" width="{width:.3f}" height="23" fill="{color}" stroke="white" stroke-width=".6"/>')
  label=frame.split(' (')[0][:max(0,int(width/8)-1)]
  if label:svg.append(f'<text x="{start+2:.2f}" y="{y+16}" font-size="12" font-family="monospace">{escape(label)}</text>')
  svg.append('</g>');draw(path,start);start+=width
draw((),0);(out/'flamegraph.svg').write_text(''.join(svg)+'</svg>',encoding='utf8')
# Render a collapsed flame graph for print, grouping by call chain below summary.
counts=Counter()
for frames,n in stacks:
 for j,f in enumerate(frames):
  if in_summary(f):
   seq=tuple(x.split(' (')[0] for x in frames[j:j+5])
   for k in range(1,len(seq)+1):counts[seq[:k]]+=n
   break
w=1450;im=Image.new('RGB',(w,280),'white');g=ImageDraw.Draw(im);font=ImageFont.truetype('C:/Windows/Fonts/arial.ttf',19)
def paint(parent,left):
 for path in sorted(k for k in counts if len(k)==len(parent)+1 and k[:-1]==parent):
  width=counts[path]*w/counts[('summary',)];y=235-(len(path)-1)*46
  if width>1:
   g.rectangle((left,y,left+width-1,y+42),fill=(255,145+sum(map(ord,path[-1]))%65,79))
   txt=path[-1]+' '+str(counts[path])
   while txt and g.textlength(txt,font=font)>width-6:txt=txt[:-1]
   if txt:g.text((left+3,y+9),txt,font=font,fill='black')
  paint(path,left);left+=width
paint((),0);im.save(out/'flame-detail.png')
print(total,own.most_common(5))
