"""Frame-local recognition and registration. No disk or network access."""
import re
from collections import Counter
from .line_ocr import recognize


def consensus(image, bounds, unit, key, valid):
    x,t,r,b = bounds
    votes = []
    for pad in (4, 6, 3, 8):
        dy = round(pad*unit)
        text, score = recognize(image,(x-round(5*unit),t-dy,r+round(10*unit),b+dy))
        if score >= .93:
            value = key(text)
            if valid(value):
                votes.append(value)
            elif score >= .98 and value:
                return None
    return votes[0] if len(votes)>=2 and len(set(votes))==1 else None


def label_band(image, x, cy, unit):
    """Find all label ink, including unhighlighted suffixes, after the avatar."""
    import numpy as np
    l=x-round(6*unit)
    top=cy-round(12*unit)
    if l<0 or top<0:
        return None
    crop=image.crop((l,top,min(image.width,x+round(260*unit)),cy+round(12*unit)))
    a=np.asarray(crop.convert("RGB"),dtype=np.int16)
    if a.shape[1]<30:
        return None
    bg=np.median(a[:,:3],axis=(0,1))
    ink=np.max(abs(a-bg),axis=2)>34
    cols=np.flatnonzero(ink.any(axis=0))
    if not len(cols) or abs(l+cols[0]-x)>round(4*unit):
        return None
    # Stop only at a gap wider than a complete glyph.
    gaps=np.flatnonzero(np.diff(cols)>round(15*unit))
    end=int(cols[gaps[0]] if len(gaps) else cols[-1])+1
    if end+round(9*unit)>=a.shape[1] or end<round(15*unit):
        return None
    ys=np.flatnonzero(ink[:,:end].any(axis=1))
    if not len(ys) or ys[-1]-ys[0]<7*unit or ys[-1]-ys[0]>20*unit:
        return None
    return int(l+cols[0]),int(top+ys[0]),l+end,int(top+ys[-1]+1)


def time_bands(image, box, unit):
    """Only use isolated, centered low-contrast ink on a uniform background."""
    import numpy as np
    x,y,r,b=box
    mid=(x+r)//2
    radius=round(140*unit)
    if radius*2>=r-x:
        return
    a=np.asarray(image.crop((mid-radius,y,mid+radius,b)).convert("L"),dtype=np.int16)
    bg=int(np.median(a))
    ink=np.abs(a-bg)>22
    rows=np.flatnonzero(ink.any(axis=1))
    for band in np.split(rows,np.flatnonzero(np.diff(rows)>2)+1):
        if not 7*unit<=len(band)<=18*unit:
            continue
        t,z=int(band[0]),int(band[-1])+1
        if t<5 or z>len(a)-5 or z-t>19*unit:
            continue
        cols=np.flatnonzero(ink[t:z].any(axis=0))
        l,q=int(cols[0]),int(cols[-1])+1
        if abs((l+q)/2-radius)>16*unit or not 21*unit<q-l<210*unit:
            continue
        if np.abs(a[t:z]-bg).max()>155:
            continue
        yield mid-radius+l,y+t,mid-radius+q,y+z


def register(old, new):
    """Unique vertical translation from high-contrast horizontal gradients."""
    import numpy as np
    if old.size!=new.size or min(old.size)<160:
        return None
    def edges(im):
        a=np.asarray(im,dtype=np.int16)[8:-8,12:-20]
        return np.abs(np.diff(a,axis=1))>32
    a,b=edges(old),edges(new)
    p,q=a.sum(1).astype(float),b.sum(1).astype(float)
    h=len(p)
    # Require a long overlapping strip and no competing displacement.
    candidates=[]
    for d in range(12,h-100):
        u,v=p[:-d],q[d:]
        du,dv=u-u.mean(),v-v.mean()
        norm=float(du@du)*float(dv@dv)
        if norm and float(du@dv)>.91*norm**.5 and u.sum()>260:
            candidates.append(d)
    hits=[]
    for d in candidates[:32]:
        u,v=a[:-d],b[d:]
        rows=np.flatnonzero(u.sum(1)>5)
        if len(rows)<18 or rows[-1]-rows[0]<60:
            continue
        if (u^v).sum() < .06*(u|v).sum():
            hits.append(d)
    return hits[0] if len(hits)==1 and len(candidates)<=32 else None


def splice(older, previous, accumulated, dy, normalize):
    if not dy or not all(hasattr(r,'top') for r in list(older)+list(previous)):
        return None
    left,right=([normalize(x) for x in rows] for rows in (older,previous))
    kept=[normalize(x) for x in accumulated]
    for i,a in enumerate(older):
        for j,b in enumerate(previous):
            if (abs(a.top-b.top-dy)>3 or abs(a.left-b.left)>5 or
                    left[i]!=right[j] or len(left[i])<2 or kept[:j+1]!=right[:j+1]):
                continue
            merged=older[:i]+accumulated[j:]
            # No row, including repeated replies, may disappear from either view.
            if Counter(left)|Counter(kept) <= Counter(map(normalize,merged)):
                return merged
    return None


def pixel_prefix(older, previous, accumulated, dy, normalize, old, new, box):
    """Prepend newly exposed rows only when the old text pixels remain intact."""
    if not dy or len(previous) < 4 or old.size != new.size:
        return None
    if any(not hasattr(row, "ocr_box") for row in older + previous):
        return None
    # A stationary banner at the top must still be retained exactly once.
    fixed = 0
    for a, b in zip(older, previous):
        if a.ocr_box != b.ocr_box or a != b:
            break
        fixed += 1
    if fixed > 1 or len(previous) <= fixed or accumulated[:fixed+1] != previous[:fixed+1]:
        return None
    ref = previous[fixed]
    if len(normalize(ref)) < 4:
        return None
    x, y = box[:2]
    for i in range(fixed + 1, len(older)):
        if older[i] != ref or abs(older[i].top - ref.top - dy) > 2:
            continue
        overlap = older[i:]
        if len(overlap) < 4 or len(overlap) > len(previous) - fixed:
            continue
        if overlap[-1].top - overlap[0].top < 80:
            continue
        for a, b in zip(overlap, previous[fixed:]):
            l, t, r, d = a.ocr_box
            if abs(t - b.top - dy) > 3 or abs(l - b.left) > 6:
                break
            if normalize(a) == normalize(b):
                continue
            # The same glyphs may be decoded differently near the crop edge.
            # Require exact pixel equality across both word boxes.
            L, T, R, D = b.ocr_box
            u, v = min(l,L)-x, min(t-dy,T)-y
            w, h = max(r,R)-x, max(d-dy,D)-y
            if u < 0 or v < 0 or w > old.width or h+dy > new.height:
                break
            first = old.crop((u,v,w,h))
            second = new.crop((u,v+dy,w,h+dy))
            lo, hi = first.getextrema()
            if hi-lo < 30 or first.tobytes() != second.tobytes():
                break
        else:
            return older[:i] + accumulated[fixed:]
    return None
