# Prepare the watermark-removal runtime of a Tiro folder once (like app\python, it is kept between builds).
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File share\prepare_wm_runtime.ps1 [-Out D:\Tiro] -Lama <lama_mmdft2_op17.onnx>
#
# Watermark removal (tiro_subs.wm) runs in its own process with its own onnxruntime, so the window and the subtitle
# worker keep Tiro's CPU onnxruntime 1.31. It needs, none of which is kept in git:
#   app\wm\ort    onnxruntime-gpu 1.29.0 (CUDA 12 build, cp312 win_amd64), installed without dependencies: numpy
#                 and the rest come from app\python. Index: the onnxruntime-cuda-12 feed below.  ~526 MB
#   app\wm\cuda   cudart64_12.dll from nvidia-cuda-runtime-cu12 12.9.79 (cuBLAS/cuDNN/NVRTC are taken from
#                 app\python\Lib\site-packages\nvidia, already there for faster-whisper).
#   models\lama\lama_mmdft2_op17.onnx   big-lama exported by tools\export_lama_onnx.py (205,259,317 bytes).
# Any Python with pip can run this; the wheels are chosen for the embedded CPython 3.12, not for the caller.
param(
    [string]$Out = 'D:\Tiro',
    [Parameter(Mandatory = $true)][string]$Lama,
    [string]$Python = 'python'
)
$ErrorActionPreference = 'Stop'
$wm = Join-Path $Out 'app\wm'
$target = '--python-version', '3.12', '--platform', 'win_amd64', '--only-binary=:all:', '--no-deps', '--upgrade'

& $Python -m pip install @target --target "$wm\ort" --index-url 'https://aiinfra.pkgs.visualstudio.com/PublicPackages/_packaging/onnxruntime-cuda-12/pypi/simple/' 'onnxruntime-gpu==1.29.0'
if ($LASTEXITCODE) { throw 'onnxruntime-gpu install failed' }

$tmp = Join-Path ([IO.Path]::GetTempPath()) ('tiro_cudart_' + [guid]::NewGuid().ToString('N'))
& $Python -m pip install @target --target $tmp 'nvidia-cuda-runtime-cu12==12.9.79'
if ($LASTEXITCODE) { throw 'nvidia-cuda-runtime-cu12 install failed' }
New-Item -ItemType Directory -Force "$wm\cuda" | Out-Null
Copy-Item "$tmp\nvidia\cuda_runtime\bin\cudart64_12.dll" "$wm\cuda\" -Force
$lic = Get-ChildItem "$tmp\nvidia_cuda_runtime_cu12-12.9.79.dist-info\licenses" -File | Select-Object -First 1
if ($lic) { Copy-Item $lic.FullName "$wm\cuda\cudart_License.txt" -Force }
Remove-Item $tmp -Recurse -Force

New-Item -ItemType Directory -Force "$Out\models\lama" | Out-Null
Copy-Item $Lama "$Out\models\lama\lama_mmdft2_op17.onnx" -Force
"watermark runtime ready in $Out"
