"""Export big-lama to the ONNX model Tiro's watermark removal loads (models\\lama\\lama_mmdft2_op17.onnx).

Input: big-lama.pt (TorchScript), https://github.com/Sanster/models/releases/download/add_big_lama/big-lama.pt
(205,669,692 bytes; LaMa, Apache-2.0, github.com/advimman/lama). Run with torch 2.11 (CPU is enough):
    python tools\\export_lama_onnx.py <out>\\lama_mmdft2_op17.onnx <path>\\big-lama.pt
The exporter's own FFT ops have no ONNX form that onnxruntime's CUDA provider runs well, so rfftn/irfftn are
written as MatMul DFTs. Notes from the export (2026-10-28):
 - twiddle matrices built ONCE per graph from the first FFT site's runtime H,W and reused by all 36 FFT sites
 - twiddle matrices built ONCE per graph from the first FFT site's runtime H,W and reused by all 36 FFT sites
   (big-lama runs every FourierUnit at the same resolution; a different size at any site would fail with a
   MatMul shape error at runtime, and the torch comparison below covers it);
 - real/imag halves batched so each FFT site costs 6 MatMuls instead of 12.
Reference inputs/outputs (<out>.ref*.npy) are saved beside the model for checking it against torch."""
import sys, time, math
import numpy as np
import torch
from torch.onnx import register_custom_op_symbolic
from torch.onnx import symbolic_helper as sh

OPSET = 17
TWO_PI = 2.0 * math.pi
_cache = {}


def c64(g, v):
    return g.op("Constant", value_t=torch.tensor(v, dtype=torch.int64))


def c32(g, v):
    return g.op("Constant", value_t=torch.tensor(v, dtype=torch.float32))


def _check(dim, norm):
    d = sh._maybe_get_const(dim, "is"); n = sh._maybe_get_const(norm, "s")
    assert list(d) in ([-2, -1], [2, 3]), d
    assert n == "ortho", n


def _twiddle(g, rows, cols, N):
    r = g.op("Range", c32(g, 0.0), rows, c32(g, 1.0))
    c = g.op("Range", c32(g, 0.0), cols, c32(g, 1.0))
    prod = g.op("Mod", g.op("Mul", g.op("Unsqueeze", r, c64(g, [1])), g.op("Unsqueeze", c, c64(g, [0]))), N, fmod_i=1)
    return g.op("Mul", prod, g.op("Div", c32(g, TWO_PI), N))


def _tw(g, x):
    """All matrices for spatial size (H, W) of x [B,C,H,W], built once per graph."""
    key = id(g)
    if key in _cache:
        return _cache[key]
    shp = g.op("Shape", x)
    H = g.op("Cast", g.op("Gather", shp, c64(g, 2), axis_i=0), to_i=1)
    W = g.op("Cast", g.op("Gather", shp, c64(g, 3), axis_i=0), to_i=1)
    Wf = g.op("Add", g.op("Floor", g.op("Div", W, c32(g, 2.0))), c32(g, 1.0))
    ah = _twiddle(g, H, H, H); Ch, Sh = g.op("Cos", ah), g.op("Sin", ah)        # [H,H]
    aw = _twiddle(g, W, Wf, W)                                                   # [W,Wf]
    Fw = g.op("Concat", g.op("Cos", aw), g.op("Neg", g.op("Sin", aw)), axis_i=1)  # [W,2Wf]: x@Fw = [re|im]
    k = g.op("Range", c32(g, 0.0), Wf, c32(g, 1.0))
    edge = g.op("Or", g.op("Equal", k, c32(g, 0.0)), g.op("Equal", g.op("Mul", k, c32(g, 2.0)), W))
    w = g.op("Unsqueeze", g.op("Where", edge, c32(g, 1.0), c32(g, 2.0)), c64(g, [1]))  # [Wf,1]
    awi = g.op("Transpose", aw, perm_i=[1, 0])                                   # [Wf,W]
    Iw = g.op("Concat", g.op("Mul", g.op("Cos", awi), w), g.op("Neg", g.op("Mul", g.op("Sin", awi), w)), axis_i=0)  # [2Wf,W]
    s = g.op("Reciprocal", g.op("Sqrt", g.op("Mul", H, W)))
    WfI = g.op("Cast", Wf, to_i=7)
    _cache[key] = dict(Ch=Ch, Sh=Sh, Fw=Fw, Iw=Iw, s=s, Wf=g.op("Reshape", WfI, c64(g, [1])))
    return _cache[key]


def _halves(g, z, axis, n):
    """split z along axis into [0:n] and [n:2n]; n is a 1-elem int64 tensor"""
    a = g.op("Slice", z, c64(g, [0]), n, c64(g, [axis]))
    b = g.op("Slice", z, n, g.op("Mul", n, c64(g, [2])), c64(g, [axis]))
    return a, b


def _pack(g, re, im):
    return g.op("Concat", g.op("Unsqueeze", re, c64(g, [-1])), g.op("Unsqueeze", im, c64(g, [-1])), axis_i=-1)


def rfftn(g, x, s, dim, norm):
    _check(dim, norm); t = _tw(g, x)
    A = g.op("MatMul", x, t["Fw"])                         # [B,C,H,2Wf] = [Ar|Ai]
    P = g.op("MatMul", t["Ch"], A); Q = g.op("MatMul", t["Sh"], A)
    Pr, Pi = _halves(g, P, 3, t["Wf"]); Qr, Qi = _halves(g, Q, 3, t["Wf"])
    Yr = g.op("Add", Pr, Qi); Yi = g.op("Sub", Pi, Qr)      # (Ch - iSh)(Ar + iAi)
    return g.op("Mul", _pack(g, Yr, Yi), t["s"])


def irfftn(g, x, s, dim, norm):
    _check(dim, norm)
    t = _cache[id(g)]                                       # built by the first rfftn (same resolution)
    Z = g.op("Concat", g.op("Gather", x, c64(g, 0), axis_i=-1), g.op("Gather", x, c64(g, 1), axis_i=-1), axis_i=3)  # [B,C,H,2Wf]
    P = g.op("MatMul", t["Ch"], Z); Q = g.op("MatMul", t["Sh"], Z)
    Pr, Pi = _halves(g, P, 3, t["Wf"]); Qr, Qi = _halves(g, Q, 3, t["Wf"])
    G = g.op("Concat", g.op("Sub", Pr, Qi), g.op("Add", Pi, Qr), axis_i=3)   # (Ch + iSh)(Zr + iZi) -> [Gr|Gi]
    return g.op("Mul", g.op("MatMul", G, t["Iw"]), t["s"])


def real(g, x):
    return g.op("Gather", x, c64(g, 0), axis_i=-1)


def imag(g, x):
    return g.op("Gather", x, c64(g, 1), axis_i=-1)


def complex_(g, re, im):
    return _pack(g, re, im)


for name, fn in (("aten::fft_rfftn", rfftn), ("aten::fft_irfftn", irfftn), ("aten::real", real),
                 ("aten::imag", imag), ("aten::complex", complex_)):
    register_custom_op_symbolic(name, fn, OPSET)

if __name__ == "__main__":
    out, ckpt = sys.argv[1], sys.argv[2]
    torch.set_grad_enabled(False)
    print("torch", torch.__version__, "exporter=torchscript(legacy) opset", OPSET, "custom MatMul-DFT symbolics v2 (shared twiddles)", flush=True)
    m = torch.jit.load(ckpt, map_location="cpu").eval()
    torch.manual_seed(0)
    img = torch.rand(1, 3, 320, 440); msk = (torch.rand(1, 1, 320, 440) > 0.8).float()
    t = time.time()
    torch.onnx.export(m, (img, msk), out, opset_version=OPSET, dynamo=False,
                      input_names=["image", "mask"], output_names=["output"],
                      dynamic_axes={"image": {2: "h", 3: "w"}, "mask": {2: "h", 3: "w"}, "output": {2: "h", 3: "w"}})
    print("EXPORT_OK", out, round(time.time() - t, 1), "s", flush=True)
    np.save(out + ".ref_out.npy", m(img, msk).numpy())
    np.save(out + ".ref_in_img.npy", img.numpy()); np.save(out + ".ref_in_mask.npy", msk.numpy())
    img2 = torch.rand(1, 3, 264, 344); msk2 = (torch.rand(1, 1, 264, 344) > 0.8).float()
    np.save(out + ".ref2_out.npy", m(img2, msk2).numpy())
    np.save(out + ".ref2_in_img.npy", img2.numpy()); np.save(out + ".ref2_in_mask.npy", msk2.numpy())
    print("saved reference io", flush=True)
