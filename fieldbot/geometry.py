"""Topological neighbor checks; no centroid distance guesses across roads."""
def share_edge(a,b,tolerance=1e-8):
    def rings(g):
        if g.get('type')=='Polygon':return g['coordinates'][:1]
        if g.get('type')=='MultiPolygon':return [p[0] for p in g['coordinates']]
        return []
    def cross(a,b,c):return (b[0]-a[0])*(c[1]-a[1])-(b[1]-a[1])*(c[0]-a[0])
    def overlap(a,b,c,d):
        length=((b[0]-a[0])**2+(b[1]-a[1])**2)**.5
        if length<=tolerance:return False
        if abs(cross(a,b,c))>tolerance*length or abs(cross(a,b,d))>tolerance*length:return False
        axis=0 if abs(b[0]-a[0])>=abs(b[1]-a[1]) else 1
        return min(max(a[axis],b[axis]),max(c[axis],d[axis]))-max(min(a[axis],b[axis]),min(c[axis],d[axis]))>tolerance
    for ra in rings(a):
        for rb in rings(b):
            for i in range(len(ra)-1):
                for j in range(len(rb)-1):
                    if overlap(ra[i],ra[i+1],rb[j],rb[j+1]):return True
    return False
