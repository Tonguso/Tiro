# Assemble the shareable Tiro folder (default D:\Tiro) from this repository.
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File share\build_share.ps1 [-Out D:\Tiro]
#
# The runtime (app\python) is prepared once and kept: the embedded CPython 3.12 + faster-whisper/CUDA packages of
# the portable build, plus sherpa-onnx 1.13.8 (pip) and tkinter/Tcl/Tk from python.org's tcltk.msi for 3.12.10.
# Everything else is copied from this repository on every build. Nothing user-specific is ever written into the
# folder: no settings, key, cache or logs (those live in %APPDATA%\Tiro or TIRO_HOME).
param(
    [string]$Out = 'D:\Tiro',
    [string]$Whisper = "$PSScriptRoot\..\models\whisper-large-v3-turbo",   # read only
    [string]$Ffmpeg = "$PSScriptRoot\..\vendor\ffmpeg.exe"
)
$ErrorActionPreference = 'Stop'
$proj = (Resolve-Path "$PSScriptRoot\..").Path
$app = Join-Path $Out 'app'
$py = Join-Path $app 'python'

function Mirror($from, $to) {
    robocopy $from $to /MIR /NFL /NDL /NP /NJH /NJS /XD __pycache__ /XF *.pyc | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "copy failed: $from -> $to (robocopy $LASTEXITCODE)" }
}

foreach ($need in "$py\pythonw.exe", "$py\_tkinter.pyd", "$py\tcl\tk8.6", "$py\Lib\site-packages\sherpa_onnx",
                  "$py\Lib\site-packages\faster_whisper", "$Out\models\diarization\segmentation-pyannote-3.0\model.onnx",
                  "$Out\models\diarization\embedding-titanet-small\model.onnx",
                  # watermark removal: prepared once by share\prepare_wm_runtime.ps1
                  "$app\wm\ort\onnxruntime\capi\onnxruntime_providers_cuda.dll", "$app\wm\cuda\cudart64_12.dll",
                  "$Out\models\lama\lama_mmdft2_op17.onnx") {
    if (-not (Test-Path $need)) { throw "runtime not prepared: $need is missing" }
}

Mirror "$proj\src\subs" "$app\subs"
Mirror "$PSScriptRoot\lang" "$app\lang"
Mirror "$PSScriptRoot\boot" "$app\boot"
Copy-Item "$proj\src\tiro.ico" "$app\tiro.ico" -Force
Copy-Item $Ffmpeg "$app\ffmpeg.exe" -Force
if (-not (Test-Path "$Out\models\whisper-large-v3-turbo\model.bin")) {
    robocopy $Whisper "$Out\models\whisper-large-v3-turbo" /E /NFL /NDL /NP /NJH /NJS /XF .gitattributes | Out-Null
    if ($LASTEXITCODE -ge 8) { throw 'whisper model copy failed' }
}

# The launcher: Python's own signed pythonw.exe, byte for byte, named Tiro.exe. Smart App Control lets a signed
# program run from a downloaded folder; a rebuilt unsigned exe is blocked. Its DLLs must sit beside it.
Copy-Item "$py\pythonw.exe" "$Out\Tiro.exe" -Force
foreach ($dll in 'python312.dll', 'python3.dll', 'vcruntime140.dll', 'vcruntime140_1.dll') { Copy-Item "$py\$dll" $Out -Force }
@('app\python\python312.zip', 'app\python', 'app\python\Lib\site-packages', 'app\subs', 'app\boot', 'import site') |
    Set-Content "$Out\Tiro._pth" -Encoding ascii

Copy-Item "$PSScriptRoot\README.txt", "$PSScriptRoot\THIRD_PARTY.txt" $Out -Force

# A build is clean: nothing from a test run may travel with it.
foreach ($leftover in 'settings.json', 'cache', 'logs', 'data', 'api_keys.json', 'provider.json') {
    if (Test-Path "$Out\$leftover") { Remove-Item "$Out\$leftover" -Recurse -Force }
}
Get-ChildItem $Out -Recurse -Directory -Filter __pycache__ | Remove-Item -Recurse -Force
# sitecustomize.py turns bytecode writing off, but it is imported before it can do so; ship its .pyc
# (unchecked-hash: valid wherever the folder is copied, never rewritten) so a launch writes nothing here.
& "$py\python.exe" -I -c "import py_compile, sys; py_compile.compile(sys.argv[1], doraise=True, invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)" "$app\boot\sitecustomize.py"
if ($LASTEXITCODE) { throw 'could not precompile sitecustomize.py' }

$sig = Get-AuthenticodeSignature "$Out\Tiro.exe"
if ($sig.Status -ne 'Valid') { throw "Tiro.exe is not validly signed ($($sig.Status))" }
$size = (Get-ChildItem $Out -Recurse -File | Measure-Object Length -Sum).Sum
"built: $Out  ($([math]::Round($size / 1GB, 2)) GB; Tiro.exe signed by $($sig.SignerCertificate.Subject.Split(',')[0]))"
