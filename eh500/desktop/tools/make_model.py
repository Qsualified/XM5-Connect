"""Generate the feather-white EH500 display model from geometric surfaces (millimetres)."""
from pathlib import Path
import math, struct, json
import numpy as np

TARGET = Path(__file__).resolve().parents[1] / 'assets' / 'eh500.glb'
TAU = math.tau
parts = {}
paint = {
    'Ceramic': ('eee9e4', .12, .36), 'Pearl': ('dcd5cf', .28, .32),
    'Satin': ('d0c9c4', .35, .37), 'Cushion': ('b6aea9', 0., .84),
    'Band': ('cac2ba', .0, .74), 'Lining': ('796f6b', 0., .98),
    'Joint': ('7d7472', .38, .44), 'Aluminium': ('ebe7e1', .68, .28),
    'Inset': ('383335', .18, .72), 'Foil': ('aaa3a0', .38, .42),
    'Mark': ('79736e', .10, .8), 'Led': ('9dd1cc', .16, .24)
}

def add(name, vertices, triangles):
    v = np.array(vertices, dtype=float).reshape(-1, 3)
    t = np.array(triangles, dtype=np.int32).reshape(-1, 3)
    n = np.zeros_like(v)
    a,b,c = v[t].transpose(1,0,2)
    normals = np.cross(b-a,c-a)
    for i in range(3):
        np.add.at(n,t[:, i],normals)
    n /= np.maximum(1e-12, np.linalg.norm(n,axis=1)[:,None])
    parts.setdefault(name,[]).append((v,n,t))

def mesh(name, grid, flip=False, closed=False):
    a = np.array(grid)
    h,w = a.shape[:2]
    inds = np.arange(w*h).reshape(h,w)
    if closed:
        inds=np.vstack((inds,inds[0]))
    a0=inds[:-1].ravel()
    a1=np.roll(inds[:-1],-1,axis=1).ravel()
    b0=inds[1:].ravel()
    b1=np.roll(inds[1:],-1,axis=1).ravel()
    t=np.vstack((np.stack([a0,a1,b0],1),np.stack([a1,b1,b0],1)))
    add(name,grid,t[:,::-1] if flip else t)

def ring(theta, exponent=1.0):
    xy=np.array([np.cos(theta),np.sin(theta)])
    return np.sign(xy)*abs(xy)**exponent

def sweep(name, centers, axes, radii, exp=.6, ns=24, reverse=False):
    # 闭合圆角截面的轨迹。首尾缩小，盖住端面。
    u,v = ring(np.arange(ns)*TAU/ns,exp)
    grid=[]
    for center, (ax,ay), (rx,ry) in zip(centers,axes,radii):
        pts = center+rx*u[:,None]*ax+ry*v[:,None]*ay
        grid.append(pts)
    grid=[grid[0].mean(0)+.0001*(grid[0]-grid[0].mean(0))]+grid+[grid[-1].mean(0)+.0001*(grid[-1]-grid[-1].mean(0))]
    mesh(name,grid,reverse)

def band(name, lo, hi, depth, width, offset=0, count=60):
    cs=[]; axes=[]; sizes=[]
    for t in np.linspace(lo,hi,count):
        normal=np.array([np.cos(t),np.sin(t),0])
        cs.append(np.array([88*np.cos(t),7+105*np.sin(t),0])+normal*offset)
        axes.append((normal,np.array([0,0,1])))
        sizes.append((depth, width*(.87+.13*np.sin(t))))
    sweep(name,cs,axes,sizes,.46,32,True)

def cup(side):
    # 局部坐标 x 朝外，两侧镜像。留出耳垫内腔和头梁折叠轴。
    a,b = .154,.095
    ry=np.array([[math.cos(b),0,-math.sin(b)],[0,1,0],[math.sin(b),0,math.cos(b)]])
    rz=np.array([[math.cos(a),-math.sin(a),0],[math.sin(a),math.cos(a),0],[0,0,1]])
    # 头梁较宽，耳罩底端向内收。
    mat=np.diag([side,1,1]) @ ry @ rz.T
    center=np.array([side*73,-51,0])
    def pos(u): return np.asarray(u) @ mat.T + center
    def shell(name, profile, y=0,z=0,exp=1, count=72, closed=False):
        c,s = ring(np.arange(count)*TAU/count,exp)
        rows=[]
        for x,r1,r2 in profile:
            rows.append(pos(np.stack((np.full(count,x),y+r1*c,z+r2*s),1)))
        mesh(name,rows,side<0,closed)
    def inset(name,x,y,z,h,w,depth=.25,exp=.75,count=24):
        shell(name,[(x-depth,h*.87,w*.87),(x,h,w),(x+depth*.6,h*.92,w*.92),
                    (x+depth,.005,.005)],y,z,exp,count)
    # 耳垫截面，内侧的布面位于开口下方。
    shell('Cushion',[(-5,50,40),(-7,52,42),(-13,52.8,42.6),(-21,52.2,42),
        (-27,50,40.5),(-30,47,37.5),(-31.3,42.8,33.6),(-31,38.5,29),
        (-29.3,35.2,25.5),(-26,32.8,23),(-21,31.7,22.5),(-14,31.5,22.6),
        (-7,33,23),(-5.4,37,28)],exp=.93, closed=True)
    shell('Lining',[(-5,35,24),(-9,32,23),(-11,26,18),(-11.8,.01,.01)],exp=.94)
    shell('Foil',[(-6.8,51.4,41.4),(-6.2,51.9,41.7),(-5.45,51.5,41.6)],exp=.93)
    shell('Joint',[(-5.5,51,41),(-4.3,51,41)],exp=.94)
    shell('Ceramic',[(-4.8,50.8,40.9),(-4,52.3,42.2),(-2.3,53.1,43.15),(2,53,43),
        (6,52.6,42.5),(9,51.2,41.4),(12,48,38.5),(12.4,44,35)],exp=.94)
    shell('Aluminium',[(1,53.05,43.1),(1.3,53.2,43.25),(1.8,53.15,43.18)],exp=.94)
    shell('Joint',[(9.5,49,39),(13,48.5,39.2),(15.5,46,36.7)],exp=.94)
    shell('Pearl',[(12,47.5,38.5),(14,48.3,39),(15.5,48.35,39.05),(18,47.4,38.2),
        (19.5,45.4,36.5),(20.2,42,34),(20.85,34,27.5),(21.45,21,17),(21.8,.01,.01)],exp=.94)
    # 椭圆面板的长条金属装饰、网孔和下面的麦克风阵列。
    inset('Foil',21.57,4.2,-10,3.7,13.8,.45,.63,48)
    inset('Aluminium',21.97,4.2,-10,3.35,13.35,.3,.65,48)
    inset('Mark',22.32,4.2,-13,2.04,9.15,.15,.58)
    inset('Satin',22.46,4.2,-13,1.83,8.96,.1,.55)
    inset('Foil',22.39,4.2,-.38,2.4,2.4,.2,1)
    for j in range(4):
        for i in range(22):
            inset('Inset',22.6,3.18+j*.67,-20.9+i*.74+(j%2)*.31,.203,.203,.07,1,8)
    for i in range(3):
        for j in range(5):
            inset('Inset',21.64,-9.0-2.75*j,3.7+2.8*i,.64,.64,.18,1,12)
    # 极细的刻字采用独立线段，缩小时仍能看出面板标识。
    strokes={'S':'200001212202','I':'002010120222','M':'0200112022','G':'200002222111',
             'O':'0020220200','T':'00201012'}
    for i,letter in enumerate('SIMGOT'):
        d=strokes[letter]
        pairs=[(int(d[k]),int(d[k+1])) for k in range(0,len(d),2)]
        for p,q in zip(pairs,pairs[1:]):
            if p==q:continue
            v=np.array([0,p[1]-q[1],side*(p[0]-q[0])],float)
            v=v/np.linalg.norm(v)
            centers=[pos((21.88,5.15-yy*.84,12.5+side*(7.1-i*2.49-xx*.8))) for xx,yy in (p,q)]
            sweep('Mark',centers,[(mat[:,0],mat@np.cross(v,[1,0,0]))]*2,[(.09,.10)]*2,.85,6,side<0)
    # 两侧分叉的弧形吊臂。末端贴合外壳而不穿入耳垫。
    for sign in (-1,1):
        centers=[];axes=[];sizes=[]
        for t in np.linspace(0,1.24,32):
            cy,sz=np.cos(t),np.sin(t)
            x=5.9+1.8*sz
            y=53.2*cy+5.5*math.exp(-t*6)
            z=sign*(43.4*sz+4.7*cy)
            centers.append(pos((x,y,z)))
            axes.append((mat[:,0],mat@np.array([0,cy,sign*sz])))
            sizes.append((5.05-1.0*sz,4.55-1.32*sz))
        sweep('Ceramic',centers,axes,sizes,.46,24,side*sign<0)
    # 转轴和接头
    for name,y0,y1,r,w in [('Joint',5,12,4.4,10.4),('Ceramic',7,17,5.3,13.4),
                             ('Joint',16.7,17.5,5.0,13.4)]:
        sweep(name,[np.array([side*87.6,y,0]) for y in [y0,y1]],
              [(np.array([1,0,0]),np.array([0,0,1]))]*2,[(r,w)]*2,.5,24,True)
    for dz in (-7.5,7.5):
        inset('Joint',6.55,57,dz,1.15,1.15,.27,1)
    # 耳罩下缘的 USB-C 接口和控制按键
    for t,w,k in ((-.31,4.15,'Inset'),(.19,2.25,'Inset'),(.52,4.45,'Satin'),(.76,2.05,'Satin')):
        c,s=np.cos(t),np.sin(t)
        p=np.array([.2,-52*c,42.6*s])
        normal=np.array([0,-c,s])
        axes=[(mat[:,0],mat@np.array([0,s,c]))]*2
        sweep(k,[pos(p+normal*off) for off in (0,2.05)],axes,[(1.84,w),(1.68,w*.97)],.61,16,side<0)

def export():
    blob=bytearray()
    views=[]; access=[]; materials=[]; primitives=[]
    def buf(v,kind,fmt):
        i=len(access)
        while len(blob)%4:blob.append(0)
        raw=v.astype('<f4' if fmt==5126 else '<u4').tobytes()
        views.append(dict(buffer=0,byteOffset=len(blob),byteLength=len(raw)))
        blob.extend(raw)
        row=dict(bufferView=i,componentType=fmt,count=len(v),type=kind)
        if kind=='VEC3':
            row.update(min=v.min(axis=0).tolist(),max=v.max(axis=0).tolist())
        access.append(row)
        return i
    for name,items in parts.items():
        rgb,metal,rough=paint[name]
        mats=[(c/255)**2.2 for c in bytes.fromhex(rgb)]+[1.]
        m=len(materials)
        materials.append(dict(name=name,doubleSided=True,pbrMetallicRoughness=dict(
            baseColorFactor=mats,metallicFactor=metal,roughnessFactor=rough)))
        offset=0; tris=[]
        for v,n,t in items:
            tris.append(t+offset);offset+=len(v)
        positions=np.vstack([x[0] for x in items])*.001
        normals=np.vstack([x[1] for x in items])
        primitives.append(dict(attributes=dict(POSITION=buf(positions,'VEC3',5126),
            NORMAL=buf(normals,'VEC3',5126)),indices=buf(np.concatenate(tris).ravel(),'SCALAR',5125),material=m))
    doc=dict(asset=dict(version='2.0',generator='EH500 Connect / parametric model'),
             scene=0,scenes=[dict(nodes=[0])],nodes=[dict(mesh=0,name='EH500')],
             meshes=[dict(primitives=primitives)],materials=materials,
             buffers=[dict(byteLength=len(blob))],bufferViews=views,accessors=access)
    desc=json.dumps(doc,separators=(',',':')).encode()
    desc+=b' '*(-len(desc)%4)
    data=struct.pack('<4sIII4s',b'glTF',2,28+len(blob)+len(desc),len(desc),b'JSON')+desc
    TARGET.parent.mkdir(parents=True,exist_ok=True)
    TARGET.write_bytes(data+struct.pack('<I4s',len(blob),b'BIN\0')+blob)
    print('triangles',sum(len(t) for a in parts.values() for v,n,t in a),'bytes',TARGET.stat().st_size)

if __name__=='__main__':
    band('Ceramic',.1,math.pi-.1,3.95,15.5)
    band('Band',.62,math.pi-.62,4.85,15.2,-4.7)
    for side in (-1,1):
        for t in [.102,.595]:
            p=t if side==1 else math.pi-t
            band('Joint',p-.003,p+.003,4.08,15.63,0,2)
        cup(side)
    export()
