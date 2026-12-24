# Native, side-effect-free configuration. JSON enters/exits over stdio; cancel emits nothing.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()
[Console]::InputEncoding = New-Object System.Text.UTF8Encoding($false)
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$inputConfig = [Console]::In.ReadToEnd() | ConvertFrom-Json
$videos = @($inputConfig.videos)
if ($videos.Count -eq 0) {
    $picker = New-Object System.Windows.Forms.OpenFileDialog
    $picker.Title = 'Tiro — 选择视频'
    $picker.Filter = '视频文件|*.mp4;*.mkv;*.avi;*.ts;*.m2ts;*.webm;*.mov;*.wmv;*.m4v|所有文件|*.*'
    $picker.Multiselect = $true
    if ($picker.ShowDialog() -ne 'OK') { exit 0 }
    $videos = @($picker.FileNames)
    $picker.Dispose()
}
$form = New-Object System.Windows.Forms.Form
$form.Text = 'Tiro — 字幕语言与字体'
$form.ClientSize = New-Object System.Drawing.Size(790,620)
$form.MinimumSize = New-Object System.Drawing.Size(806,659)
$form.StartPosition = 'CenterScreen'
$form.Font = New-Object System.Drawing.Font('Microsoft YaHei UI',10)
$form.AutoScaleMode = 'Dpi'
function Label($text,$x,$y,$w,$h) {
    $c = New-Object System.Windows.Forms.Label
    $c.Text=$text; $c.SetBounds($x,$y,$w,$h); $form.Controls.Add($c)
    return $c
}
$null = Label '生成前设置字幕' 24 20 730 30
$null = Label (([string]$videos.Count) + ' 个视频 · 本次设置应用于整批视频') 24 57 730 24
$list = New-Object System.Windows.Forms.TextBox
$list.Multiline=$true; $list.ReadOnly=$true; $list.ScrollBars='Vertical'; $list.Text=($videos -join "`r`n")
$list.SetBounds(24,85,742,55); $list.Anchor='Top,Left,Right'; $form.Controls.Add($list)
$null = Label '勾选字幕语言' 24 156 190 28
$null = Label '字体（系统已安装）' 225 156 300 28
$null = Label '字号（ASS）' 540 156 105 28
$null = Label '默认轨' 685 156 70 28
$fonts = @( (New-Object System.Drawing.Text.InstalledFontCollection).Families | ForEach-Object Name | Sort-Object -Unique )
$panel = New-Object System.Windows.Forms.Panel
$panel.SetBounds(24,188,742,310); $panel.AutoScroll=$true; $panel.Anchor='Top,Bottom,Left,Right'; $form.Controls.Add($panel)
$languages = @(@('original','原文（自动识别）','Segoe UI'),@('zh-Hans','简体中文','Microsoft YaHei'),@('en','English','Arial'),@('ja','日语','Yu Gothic'),@('ko','韩语','Malgun Gothic'),@('fr','法语','Arial'),@('de','德语','Arial'),@('es','西班牙语','Arial'),@('pt','葡萄牙语','Arial'),@('it','意大利语','Arial'),@('ru','俄语','Arial'))
$rows = @()
$i=0
foreach ($lang in $languages) {
    $y=$i*44
    $check=New-Object System.Windows.Forms.CheckBox
    $check.Text=$lang[1]; $check.SetBounds(0,$y,196,34); $check.Checked=($lang[0] -in @('original','en'))
    $font=New-Object System.Windows.Forms.ComboBox
    $font.DropDownStyle='DropDownList'; $font.SetBounds(201,($y+2),300,30); $font.Items.AddRange([object[]]$fonts)
    $font.SelectedItem=$lang[2]; if ($font.SelectedIndex -lt 0) { $font.SelectedIndex=0 }
    $size=New-Object System.Windows.Forms.ComboBox
    $size.DropDownStyle='DropDown'; $size.SetBounds(516,($y+2),140,30)
    $size.Items.AddRange([object[]]@('自动推荐',24,36,48,54,72)); $size.SelectedIndex=0
    $size.AccessibleDescription='自动推荐按每个视频的显示比例计算；输入 8–144 保留手动 ASS 字号。'
    $radio=New-Object System.Windows.Forms.RadioButton
    $radio.SetBounds(677,($y+2),36,30); $radio.AccessibleName=$lang[1]+' 默认字幕'; $radio.Checked=($lang[0] -eq 'en')
    $font.AccessibleName=$lang[1]+' 字体'; $size.AccessibleName=$lang[1]+' 字号'
    foreach($c in @($check,$font,$size,$radio)) { $panel.Controls.Add($c) }
    $row=@{language=$lang[0]; check=$check; font=$font; size=$size; radio=$radio}
    $rows += $row
    $update = { $font.Enabled=$check.Checked; $size.Enabled=$check.Checked; $radio.Enabled=$check.Checked }.GetNewClosure()
    $check.Add_CheckedChanged($update); & $update
    $i++
}
# Output controls share this confirmation window; no processing starts here.
$form.ClientSize = New-Object System.Drawing.Size(790,820)
$form.MinimumSize = New-Object System.Drawing.Size(806,859)
$panel.Anchor='Top,Left,Right'
$panel.Height=250
$null = Label '保存位置与文件名（已有文件请改名，不会覆盖）' 24 448 740 26
$outputRows=@()
if($videos.Count -eq 1) {
    $outputPath=New-Object System.Windows.Forms.TextBox
    $outputPath.SetBounds(24,480,610,30); $outputPath.AccessibleName='输出完整路径'
    $outputPath.Text=[System.IO.Path]::ChangeExtension($videos[0],'.tiro.mkv')
    $form.Controls.Add($outputPath)
    $browse=New-Object System.Windows.Forms.Button
    $browse.Text='另存为…'; $browse.SetBounds(646,478,120,34); $form.Controls.Add($browse)
    $browse.Add_Click({
        $save=New-Object System.Windows.Forms.SaveFileDialog
        $save.Filter='Matroska 视频 (*.mkv)|*.mkv'; $save.DefaultExt='mkv'; $save.AddExtension=$true
        $save.OverwritePrompt=$true; $save.FileName=$outputPath.Text
        if($save.ShowDialog($form) -eq 'OK') { $outputPath.Text=$save.FileName }
        $save.Dispose()
    })
} else {
    $directory=New-Object System.Windows.Forms.TextBox
    $directory.SetBounds(24,480,610,30); $directory.AccessibleName='批量输出目录'
    $directory.Text=[System.IO.Path]::GetDirectoryName($videos[0]); $form.Controls.Add($directory)
    $browse=New-Object System.Windows.Forms.Button
    $browse.Text='选择目录…'; $browse.SetBounds(646,478,120,34); $form.Controls.Add($browse)
    $browse.Add_Click({
        $pick=New-Object System.Windows.Forms.FolderBrowserDialog
        $pick.SelectedPath=$directory.Text; $pick.ShowNewFolderButton=$false
        if($pick.ShowDialog($form) -eq 'OK') { $directory.Text=$pick.SelectedPath }
        $pick.Dispose()
    })
    $outputPanel=New-Object System.Windows.Forms.Panel
    $outputPanel.SetBounds(24,520,742,174); $outputPanel.AutoScroll=$true; $form.Controls.Add($outputPanel)
    $n=0
    foreach($video in $videos) {
        $source=New-Object System.Windows.Forms.Label
        $source.Text=[System.IO.Path]::GetFileName($video); $source.SetBounds(0,($n*38+5),300,30)
        $name=New-Object System.Windows.Forms.TextBox
        $name.Text=[System.IO.Path]::ChangeExtension([System.IO.Path]::GetFileName($video),'.tiro.mkv')
        $name.SetBounds(310,($n*38),400,30); $name.AccessibleName='输出文件名 '+($n+1)
        $outputPanel.Controls.Add($source); $outputPanel.Controls.Add($name)
        $outputRows+=@{name=$name}; $n++
    }
}
$notice=Label '确认后才开始转写、翻译和生成 MKV；取消不调用 API、不写输出。' 24 712 740 24
$notice.Anchor='Bottom,Left,Right'
$note=Label '每条字幕独立样式；播放器须支持 ASS，且播放设备需安装所选字体。' 24 739 740 24
$note.Anchor='Bottom,Left,Right'
$cancel=New-Object System.Windows.Forms.Button
$cancel.Text='取消'; $cancel.DialogResult='Cancel'; $cancel.SetBounds(531,776,105,32); $cancel.Anchor='Bottom,Right'; $form.Controls.Add($cancel)
$ok=New-Object System.Windows.Forms.Button
$ok.Text='确认并生成'; $ok.SetBounds(649,776,117,32); $ok.Anchor='Bottom,Right'; $form.Controls.Add($ok)
$form.CancelButton=$cancel; $form.AcceptButton=$ok
$script:result=$null
$ok.Add_Click({
    $tracks=@(); $default=$null
    foreach($row in $rows) {
        if($row.check.Checked) {
            $value=$row.size.Text.Trim(); $number=0
            if($value -eq '自动推荐') { $sizeValue='auto' }
            elseif([int]::TryParse($value,[ref]$number) -and $number -ge 8 -and $number -le 144) { $sizeValue=$number }
            else { [void][System.Windows.Forms.MessageBox]::Show($form,'字号请选择自动推荐，或输入 8–144 的整数。','Tiro','OK','Warning'); return }
            $tracks+=@{language=$row.language; font=[string]$row.font.SelectedItem; size=$sizeValue}
            if($row.radio.Checked) { $default=$row.language }
        }
    }
    if($tracks.Count -eq 0 -or -not $default) {
        [void][System.Windows.Forms.MessageBox]::Show($form,'请至少勾选一种字幕，并在已勾选的语言中选择默认轨。','Tiro','OK','Warning'); return
    }
    try {
        $outputs=@(); $seen=@{}; $sources=@{}
        foreach($video in $videos) { $sources[[IO.Path]::GetFullPath($video).ToUpperInvariant()]=$true }
        if($videos.Count -eq 1) { $outputs=@($outputPath.Text) }
        else {
            foreach($entry in $outputRows) {
                $file=$entry.name.Text
                if([IO.Path]::GetFileName($file) -ne $file) { throw '逐项文件名不能包含目录。' }
                $outputs+= [IO.Path]::Combine($directory.Text,$file)
            }
        }
        foreach($output in $outputs) {
            if(-not [IO.Path]::IsPathRooted($output) -or $output -notmatch '^(?:[A-Za-z]:[\\/]|\\\\[^\\]+\\[^\\]+\\)') { throw '请选择完整输出路径。' }
            foreach($part in ($output.Substring([IO.Path]::GetPathRoot($output).Length) -split '[\\/]')) {
                if(-not $part -or $part -match '[<>:"|?*\x00-\x1f]' -or $part -match '[. ]$' -or $part -match '^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?$') { throw '输出路径含无效名称。' }
            }
            $full=[IO.Path]::GetFullPath($output); $key=$full.ToUpperInvariant()
            if([IO.Path]::GetExtension($full) -ine '.mkv') { throw '输出文件名必须以 .mkv 结尾。' }
            if($seen.ContainsKey($key) -or $sources.ContainsKey($key)) { throw '输出路径重复或与输入视频相同，请改名。' }
            if(Test-Path -LiteralPath $full) { throw "目标已存在，请改名：$full" }
            $parent=[IO.Path]::GetDirectoryName($full)
            if(-not [IO.Directory]::Exists($parent)) { throw '输出目录不存在，请选择已有目录。' }
            $probe=[IO.Path]::Combine($parent,[IO.Path]::GetRandomFileName())
            $stream=New-Object IO.FileStream($probe,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None,1,[IO.FileOptions]::DeleteOnClose)
            $stream.Dispose(); $seen[$key]=$true
        }
    } catch {
        [void][System.Windows.Forms.MessageBox]::Show($form,$_.Exception.Message,'Tiro — 输出位置','OK','Warning'); return
    }
    $script:result=@{videos=@($videos); outputs=@($outputs); tracks=@($tracks); default_language=$default}
    $form.DialogResult='OK'; $form.Close()
})
[void]$form.ShowDialog()
if($null -ne $script:result) { [Console]::Write(($script:result | ConvertTo-Json -Depth 6 -Compress)) }
$form.Dispose()
