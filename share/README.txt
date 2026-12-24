TIRO: AI SUBTITLES FOR YOUR VIDEOS
(中文说明在下面)

Tiro listens to a video, writes down what is said, translates it with the AI service you choose, and saves a new
file "<video name>.tiro.mkv" with the subtitles inside. Your original video is never changed. A new subtitle line
starts wherever the speaking voice changes, in the original and in every translation.

STARTING TIRO
1. Copy the whole Tiro folder anywhere (for example D:\Tiro). Keep everything in it together.
2. Double-click Tiro.exe. There is nothing to install.
3. Drop videos onto the window (or click "Add videos…"), tick the subtitle languages, press Start.
   The new MKV opens in any modern player (PotPlayer, mpv, VLC); English is the default track unless you choose
   another one.

FIRST LAUNCH: YOUR TRANSLATION KEY
The first time Tiro starts, it asks which AI service should translate and for your API key from that service.
The key box hides what you type. Tiro sends one very small request to check the key before saving it; if the key
is wrong, it says so and saves nothing. You can change the service, the model or the key later with Settings….
Speech recognition happens on your computer; only the transcript text is sent to the service. Each service bills
you for its use under your own account.

SERVICES
  Anthropic (Claude)   default model claude-sonnet-5-5   key: https://console.anthropic.com/settings/keys
  OpenAI               default model gpt-6.1-sol         key: https://platform.openai.com/api-keys
  Google Gemini        default model gemini-3.8-flash    key: https://aistudio.google.com/apikey
  DeepSeek             default model deepseek-flash      key: https://platform.deepseek.com/api_keys
  Other OpenAI-compatible service (Qwen/DashScope, Kimi, a local server…): enter its base URL, ending in /v1,
  and the model name it expects.
You can type another model name of the same service in Settings. Anthropic was tested with live requests;
the other services were tested against recorded-format replies only, so a first real run is worth watching.

WHAT YOUR COMPUTER NEEDS
- Windows 10 or 11, 64-bit.
- An NVIDIA graphics card with a current NVIDIA driver. Tiro uses it to recognise speech. Without one Tiro shows
  a message and cannot make subtitles. About 6 GB of graphics memory is enough.
- About 4 GB of disk space for the folder, plus room for the new MKV files.
- An internet connection for translation.

SMART APP CONTROL AND "WINDOWS PROTECTED YOUR PC"
Tiro.exe is the official, digitally signed Python program from the Python Software Foundation under another name,
which is why Windows Smart App Control lets it start even from a downloaded folder. If Windows still shows
"Windows protected your PC" (SmartScreen), click "More info" and then "Run anyway". Do not turn Smart App Control
off for Tiro; it is not needed.
If you unpack Tiro from a ZIP file, use "Extract all" first; do not run it from inside the ZIP.

WHERE YOUR DATA IS KEPT
Nothing personal is written into the Tiro folder, so it can be copied or shared as it is. Everything that belongs
to you is in your Windows profile:
  Tiro\app\data\provider.json   the chosen service and model, and your key, encrypted for your Windows account
  Tiro\app\data\settings.json   window choices (languages, fonts, sizes, output folder, interface language)
  Tiro\app\data\cache\          transcripts and translations kept so a re-run does not pay twice
  Tiro\app\data\logs\tiro.log   the log ("Open log" in the window)
To remove your key and everything else, delete the folder Tiro\app\data. Advanced: set the environment variable
TIRO_HOME to keep these files somewhere else.

IF SOMETHING GOES WRONG
The message under the progress bars says what happened; "Open log" shows the details. A file named
<video name>.tiro.mkv that already exists is never overwritten: rename or move it and start again.


==================================================================================================================
TIRO：为视频生成 AI 字幕

Tiro 会听视频里的语音，转写成文字，再用你选择的 AI 服务翻译，最后另存为一个新的“<视频名>.tiro.mkv”文件，字幕就
在其中。原视频不会被改动。说话的声音一换，字幕就另起一行，原文和每种译文都是如此。

如何打开
1. 把整个 Tiro 文件夹复制到任意位置（例如 D:\Tiro），里面的文件要放在一起。
2. 双击 Tiro.exe 即可，无需安装。
3. 把视频拖进窗口（或点击“添加视频…”），勾选字幕语言，点击“开始”。生成的 MKV 可用 PotPlayer、mpv、VLC 等常见
   播放器打开；除非你另选，默认字幕轨是英语。

第一次打开：填写翻译密钥
第一次打开时，Tiro 会请你选择用哪个 AI 服务翻译，并填写该服务的 API 密钥。输入框不会显示你输入的内容。保存前，
Tiro 会发一个很小的请求检查密钥；密钥不对时会直接告诉你，并且不会保存。以后可以在“设置…”里更换服务、模型或密钥。
语音识别在你的电脑上完成，发给服务的只有转写出来的文字。翻译费用由各服务按你自己的账户收取。

可选的服务
  Anthropic（Claude）  默认模型 claude-sonnet-5-5   获取密钥：https://console.anthropic.com/settings/keys
  OpenAI               默认模型 gpt-6.1-sol         获取密钥：https://platform.openai.com/api-keys
  Google Gemini        默认模型 gemini-3.8-flash    获取密钥：https://aistudio.google.com/apikey
  DeepSeek（深度求索） 默认模型 deepseek-flash      获取密钥：https://platform.deepseek.com/api_keys
  其他兼容 OpenAI 的服务（通义千问/百炼、Kimi、本地服务器等）：填写以 /v1 结尾的接口地址和该服务要求的模型名称。
在“设置…”里也可以改填同一服务的其他模型名称。Anthropic 经过真实请求测试；其他服务只用按其回复格式模拟的数据测试过，
第一次正式使用时建议留意结果。

电脑需要什么
- 64 位 Windows 10 或 11。
- NVIDIA 显卡，并装有较新的 NVIDIA 驱动。Tiro 用它识别语音；没有 NVIDIA 显卡时，Tiro 会显示提示，无法生成字幕。
  约 6 GB 显存即可。
- 文件夹本身约 4 GB 磁盘空间，另需存放新 MKV 文件的空间。
- 翻译需要联网。

关于“智能应用控制”和“Windows 已保护你的电脑”
Tiro.exe 就是 Python 软件基金会官方发布、带数字签名的 Python 程序，只是换了名字，所以即使文件夹是从网上下载的，
Windows 的“智能应用控制”也允许它运行。如果 Windows 仍然弹出“Windows 已保护你的电脑”（SmartScreen），请点
“更多信息”，再点“仍要运行”。不需要为 Tiro 关闭“智能应用控制”。
如果 Tiro 是 ZIP 压缩包，请先“全部解压缩”，不要在压缩包里直接运行。

你的数据存放在哪里
Tiro 文件夹里不会写入任何个人数据，所以可以原样复制或分享。属于你的文件都在你的 Windows 用户目录里：
  Tiro\app\data\provider.json   选择的服务和模型，以及按你的 Windows 账户加密的密钥
  Tiro\app\data\settings.json   窗口里的选择（语言、字体、字号、输出文件夹、界面语言）
  Tiro\app\data\cache\          转写和翻译的缓存，重新处理同一视频时不必再付费
  Tiro\app\data\logs\tiro.log   日志（窗口里的“打开日志”）
要删除密钥和以上所有内容，删除 Tiro\app\data 文件夹即可。进阶：设置环境变量 TIRO_HOME 可以把这些文件放到别处。

出现问题时
进度条下方的提示会说明发生了什么；“打开日志”可以看详细信息。已经存在的“<视频名>.tiro.mkv”不会被覆盖：请改名
或移走它，再重新开始。
