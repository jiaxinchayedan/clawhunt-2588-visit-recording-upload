# 把真实命令/检查脚本输出渲染成 PNG（本地渲染，非设备照片）。
# 用法：powershell -File tools/render_text_png.ps1 -In <txt> -Out <png> -Title <标题>
param(
  [Parameter(Mandatory=$true)][string]$In,
  [Parameter(Mandatory=$true)][string]$Out,
  [string]$Title = "",
  [int]$Width = 1600,
  [int]$FontSize = 15
)
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Drawing
$lines = Get-Content -LiteralPath $In -Encoding UTF8
$font = New-Object System.Drawing.Font("Microsoft YaHei", $FontSize, [System.Drawing.FontStyle]::Regular)
$titleFont = New-Object System.Drawing.Font("Microsoft YaHei", 20, [System.Drawing.FontStyle]::Bold)
$probe = New-Object System.Drawing.Bitmap(10, 10)
$pg = [System.Drawing.Graphics]::FromImage($probe)
$lineH = [int][Math]::Ceiling($pg.MeasureString("测试Ay", $font).Height) + 4
$pg.Dispose(); $probe.Dispose()
$height = 90 + ($lines.Count * $lineH) + 40
$bmp = New-Object System.Drawing.Bitmap($Width, $height)
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.Clear([System.Drawing.Color]::FromArgb(255, 16, 20, 26))
$g.TextRenderingHint = [System.Drawing.Text.TextRenderingHint]::AntiAliasGridFit
$brush = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(255, 222, 228, 236))
$accent = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(255, 120, 200, 160))
$g.DrawString($Title, $titleFont, $accent, 24, 22)
$y = 80
foreach ($line in $lines) {
  $g.DrawString($line, $font, $brush, 24, $y)
  $y += $lineH
}
$g.Dispose()
$bmp.Save($Out, [System.Drawing.Imaging.ImageFormat]::Png)
$bmp.Dispose()
Write-Output ("saved {0} {1}x{2} lines={3}" -f $Out, $Width, $height, $lines.Count)
