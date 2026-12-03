"""Analog video demodulator: FM composite video (NTSC/PAL) -> pictures.

    from fpvscan.demod import VideoDecoder, recommended_capture

    dec = VideoDecoder()                       # standard and polarity are detected
    params = recommended_capture(None)         # {"fs": ..., "bw": ..., "n": ...}
    cap = radio.capture(fc, params["fs"], params["bw"], params["n"], fresh=False)
    for frame in dec.decode(cap):              # usually one Frame per capture
        show(frame.image)                      # uint8 RGB, 640x480 (NTSC) or 768x576 (PAL)
"""
from .decoder import VideoDecoder, recommended_capture
from .standards import NTSC, PAL, STANDARDS, Standard

__all__ = ["VideoDecoder", "recommended_capture", "NTSC", "PAL", "STANDARDS", "Standard"]
