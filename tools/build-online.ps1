param([string]$OutputDirectory)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
if (!$OutputDirectory) { $OutputDirectory = Join-Path $root ('out/online-' + (Get-Date -Format 'yyyyMMdd-HHmmss')) }
if (Test-Path -LiteralPath $OutputDirectory) { throw 'Choose a new output directory.' }
$output = [IO.Path]::GetFullPath($OutputDirectory)
New-Item -ItemType Directory -Path "$output/bin", "$output/licenses" | Out-Null
$csc = "$env:WINDIR/Microsoft.NET/Framework64/v4.0.30319/csc.exe"
$onlineSource = (Get-Item -LiteralPath (Join-Path $root 'release/online/Online.cs')).FullName
$settingsSource = (Get-Item -LiteralPath (Join-Path $root 'release/Settings.cs')).FullName
$manifest = (Get-Item -LiteralPath (Join-Path $root 'release/app.manifest')).FullName
$launcher = Join-Path $output 'Play PSU Online.exe'
& $csc /nologo /optimize+ /platform:x64 /target:winexe /r:System.Windows.Forms.dll /r:System.Drawing.dll /r:System.Core.dll /r:System.Web.Extensions.dll /r:System.Xml.dll "/win32manifest:$manifest" "/out:$launcher" $onlineSource $settingsSource
if ($LASTEXITCODE) { throw 'Online launcher build failed.' }
foreach ($name in @('psu.exe','rexgpu-psu.dll','rexruntime.dll')) { Copy-Item -LiteralPath "$root/out/build/win-amd64-release/$name" -Destination "$output/bin/$name" }
$vs = & "${env:ProgramFiles(x86)}/Microsoft Visual Studio/Installer/vswhere.exe" -latest -products '*' -property installationPath
$crt = Get-ChildItem "$vs/VC/Redist/MSVC" -Directory | Where-Object Name -Match '^\d+\.' | Sort-Object { [version]$_.Name } -Descending | Select-Object -First 1
if (!$crt) { throw 'App-local Visual C++ runtime not found.' }
Get-ChildItem "$($crt.FullName)/x64/Microsoft.VC143.CRT/*.dll" -File | Copy-Item -Destination "$output/bin"
Get-ChildItem "$root/release/licenses" -File | Copy-Item -Destination "$output/licenses"
Copy-Item "$root/third_party/rexglue-LICENSE.txt" "$output/licenses/ReXGlue-Xenia.txt"
Copy-Item "$vs/Licenses/1033/Redist.txt" "$output/licenses/Microsoft-Redist.txt"
Copy-Item "$root/release/online/README.md" "$output/Read me.txt"
& "$PSScriptRoot/check-release-privacy.ps1" -Root $output
Add-Type -AssemblyName System.IO.Compression.FileSystem
[IO.Compression.ZipFile]::CreateFromDirectory($output, ($output + '.zip'), [IO.Compression.CompressionLevel]::Optimal, $false)
Write-Output "Online package: $output"
