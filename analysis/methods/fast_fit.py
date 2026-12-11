"""C++ exact piecewise-linear fit with safe convex screening. Build with g++ on demand."""
import ctypes as C, itertools, subprocess, tempfile, hashlib
from pathlib import Path
import numpy as np
P=Path(__file__).resolve().parent
src=P/'fast_lad.cpp'
# Private build directory; no executable is loaded from a predictable shared /tmp path.
_build=tempfile.TemporaryDirectory(prefix='mainnet-lad-')
lib=Path(_build.name)/'fast_lad.so'
subprocess.run(['g++','-O3','-std=c++17','-shared','-fPIC',str(src),'-o',str(lib)],check=True)
f=C.CDLL(str(lib)).allfits
f.argtypes=[C.c_void_p,C.c_void_p,C.c_void_p,C.c_int,C.c_int,C.c_int,C.c_void_p,C.c_int,C.c_double,C.c_double,C.c_double,C.c_int,C.c_int,C.c_void_p,C.c_void_p];f.restype=None
COMB={k:np.array(list(itertools.combinations(range(31),k)),dtype=np.int32) for k in (1,2,3)}
def fit(t,D,k,lo=1,hi=4,bmin=0,zero=False,seed=None,screen=True,w=None):
    t=np.ascontiguousarray(t,dtype=np.float64);D=np.ascontiguousarray(D,dtype=np.float64);n,m=D.shape
    assert n==len(t) and 1<=n<=64 and m==31 and np.isfinite(t).all() and np.isfinite(D).all()
    if w is not None:
        w=np.ascontiguousarray(w,dtype=np.float64);assert w.shape==t.shape and np.isfinite(w).all() and (w>0).all()
    cs=COMB[k]
    if seed is not None:cs=np.ascontiguousarray(np.vstack([np.array(seed,dtype=np.int32),cs]))
    out=np.zeros(3);sites=np.zeros(k,dtype=np.int32)
    f(t.ctypes.data,D.ctypes.data,None if w is None else w.ctypes.data,n,m,k,cs.ctypes.data,len(cs),lo,hi,bmin,int(zero),int(screen),out.ctypes.data,sites.ctypes.data)
    r=dict(loss=float(out[0]),mae=float(out[0]/n),alpha=float(out[1]),beta_ms=float(out[2]),sites=sorted(sites.tolist()))
    if w is not None:r['mae_ms']=float(np.mean(np.abs(t-predict(r,D))))
    return r
def predict(f,D):return f['alpha']*D[:,f['sites']].min(axis=1)+f['beta_ms']
