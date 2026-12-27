"""Local LX06 echo reference alignment. Audio always stays in memory."""
import ctypes as ct
from pathlib import Path
import numpy as np

FRAME=160
RATE=16000
def _lib():
    s=ct.CDLL(str(Path(__file__).resolve().parent/'dsp/libspeexdsp.1.dylib'))
    s.speex_echo_state_init.argtypes=[ct.c_int,ct.c_int]
    s.speex_echo_state_init.restype=ct.c_void_p
    s.speex_echo_ctl.argtypes=[ct.c_void_p,ct.c_int,ct.c_void_p]
    s.speex_echo_ctl.restype=ct.c_int
    s.speex_echo_cancellation.argtypes=[ct.c_void_p]*4
    s.speex_echo_cancellation.restype=None
    s.speex_echo_state_destroy.argtypes=[ct.c_void_p]
    s.speex_echo_state_destroy.restype=None
    return s

def pcm(x):
    return np.ascontiguousarray(np.clip(x,-32767,32767),dtype="<i2")

class Cancel:
    def __init__(self,ms=100,gain=8):
        self.s=_lib()
        self.p=self.s.speex_echo_state_init(FRAME,ms*16)
        if not self.p:raise MemoryError('AEC initialization failed')
        self.gain=gain
        self.out=np.zeros(FRAME,dtype='<i2')
        hz=ct.c_int(RATE)
        if self.s.speex_echo_ctl(self.p,24,ct.byref(hz))!=0:raise RuntimeError("AEC sampling rate")
    def __del__(self):
        if getattr(self,'p',None):
            self.s.speex_echo_state_destroy(self.p)
    def step(self,mic,ref):
        if mic.shape!=(FRAME,) or ref.shape!=(FRAME,):raise ValueError("Invalid frame")
        a=pcm(mic*self.gain)
        b=pcm(ref*self.gain)
        self.s.speex_echo_cancellation(self.p,a.ctypes.data,b.ctypes.data,self.out.ctypes.data)
        return self.out.astype(np.float32)/self.gain

def calibrate(mic,ref,n=2048,taps=768):
    """Estimate a short, causal playback->microphone response, not a recording."""
    if len(ref)<4*n or np.max(np.abs(ref))<90:raise ValueError("insufficient source")
    def spectra(x):
        a=np.lib.stride_tricks.sliding_window_view(x,n)[::n//4]
        return np.fft.rfft(np.hanning(n)*a,axis=-1)
    X=spectra(ref);Y=spectra(mic)
    p=np.sum(abs(X)**2,axis=0)
    H=np.sum(X.conj()*Y,axis=0)/(p+np.max(p)*1e-5)
    h=np.fft.irfft(H)[:taps]
    h[taps//2:]*=np.hanning(taps)[taps//2:]
    return h.astype(np.float32)
