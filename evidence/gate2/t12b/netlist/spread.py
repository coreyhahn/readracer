# SPDX-License-Identifier: Apache-2.0
# spread.py <dir with the card's calls.bin and json> <dir of tb_net_batch run dirs>: one line a run beside the card (kmer Gate 2 Task 12b)
import glob,json,sys
C=sys.argv[1]
card=open(glob.glob(C+'/*.calls.bin')[0],'rb').read(); card=[card[i:i+16] for i in range(0,len(card),16)]
cc=json.load(open(glob.glob(C+'/*.json')[0]))['counters']
some=lambda r:any(r[4:8]) or any(r[11:14])
def row(n,L,K,E,H,g): 
    s=[a for a in range(256) if some(g[a])]
    b=[a for a in s if some(card[a])]
    print(f"{n:10s} LOOKUPS {L} sum {sum(L)}  LINES {K} sum {sum(K)}  ENG_CYC {E} HWM {H}  with hit group {len(s)}, with taxon {sum(any(x[4:8]) for x in g)}, in fragments 128-255 {sum(a>=128 for a in s)}, also in the card's {len(b)}, equal {sum(g[a][4:]==card[a][4:] for a in b)}")
row('card',cc['LOOKUPS'],cc['LINES'],cc['ENG_CYC'],cc['PROBE_HWM'],card)
print('expected   LOOKUPS [390, 363, 367, 402] sum 1522  LINES [395, 371, 373, 406] sum 1545')
for d in sorted(glob.glob(sys.argv[2]+'/*')):
    try: w=[bytes.fromhex(x)[::-1] for x in open(d+'/records.txt').read().split() if x!='LAST']; v=[int(x,16) for x in open(d+'/counters.txt').read().split()[2:]]
    except Exception as e: print(d,e); continue
    g=[];i=0
    while i<len(w):
        if w[i][7]==3: g.append(w[i+1]+w[i+2]);i+=3
        else:i+=1
    at=lambda o:v[(o-0x300)//4]
    if len(g)<256: print(d,'incomplete',len(g)); continue
    row(d.split('/')[-1],[at(0x340+8*c) for c in range(4)],[at(0x360+8*c) for c in range(4)],at(0x300),[at(0x390+4*c) for c in range(4)],g)
