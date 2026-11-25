"""Sanity probe: PyTorch on the gfx1151 GPU. Prints what it finds and compares GPU results with the CPU (a silent bf16 bug would show as a large error). Exit 0 only when everything passes."""
import sys, time
import torch
ok = True
print("torch", torch.__version__, "| hip", getattr(torch.version, "hip", None), "| cuda api available:", torch.cuda.is_available(), flush=True)
if not torch.cuda.is_available(): print("FAIL: no GPU visible to PyTorch"); sys.exit(2)
print("device:", torch.cuda.get_device_name(0), "| arch:", getattr(torch.cuda.get_device_properties(0), "gcnArchName", "?"), "| total GiB:", round(torch.cuda.get_device_properties(0).total_memory / 2**30, 1))
free, total = torch.cuda.mem_get_info(); print("free/total GiB:", round(free / 2**30, 1), "/", round(total / 2**30, 1), flush=True)
torch.manual_seed(0)
for dt in (torch.float32, torch.float16, torch.bfloat16):
    a = torch.randn(1024, 1024); b = torch.randn(1024, 1024); ref = (a.to(dt) @ b.to(dt)).float()
    out = (a.to("cuda", dt) @ b.to("cuda", dt)).float().cpu(); err = (out - ref).abs().max().item(); rel = err / ref.abs().max().item()
    good = rel < (1e-3 if dt == torch.float32 else 3e-2); ok &= good; print(f"matmul {dt}: max abs err {err:.4f}, relative {rel:.5f} -> {'ok' if good else 'WRONG'}", flush=True)
x = torch.randn(1, 8, 4096); conv = torch.nn.Conv1d(8, 16, 7, padding=3); ref = conv(x); gout = conv.to("cuda")(x.to("cuda")).cpu(); err = (gout - ref).abs().max().item(); good = err < 1e-3; ok &= good
print(f"conv1d (MIOpen path): max err {err:.6f} -> {'ok' if good else 'WRONG'}", flush=True)
a = torch.randn(4096, 4096, device="cuda", dtype=torch.bfloat16); torch.cuda.synchronize(); t = time.time()
for _ in range(10): c = a @ a
torch.cuda.synchronize(); dt_s = (time.time() - t) / 10; print(f"bf16 4096x4096 matmul: {dt_s * 1000:.1f} ms = {2 * 4096**3 / dt_s / 1e12:.1f} TFLOPS", flush=True)
print("PASS" if ok else "FAIL: wrong results"); sys.exit(0 if ok else 3)
