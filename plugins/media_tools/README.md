# 媒体工具

**格式转换**可以批量转换 JPG、PNG、WebP，或把视频转成 MP4、换成 MKV 封装、提取 MP3/WAV。文件在本机处理，同名结果会加编号。视频和音频处理使用 FFmpeg。插件中心启动时优先使用 Chatfolio 附带的 FFmpeg，独立运行时可使用 PATH 上的 FFmpeg。

**媒体链接下载**接受 B 站普通视频和图文动态的 HTTPS 分享链接。图文按站点提供的正文原图地址保存。抖音视频链接可以识别，实际能否下载取决于站点是否开放；站点要求登录时，请回到原站查看。快手和抖音图集还未接通。请保存你有权保存的内容。

两个工具可以独立运行。使用 Python 环境时，从仓库根目录运行 `python -m plugins.media_tools.converter_app` 或 `python -m plugins.media_tools.downloader_app`。依赖在本目录的 `requirements.txt`。发布版下载工具内置 yt-dlp，FFmpeg 由宿主或系统提供。

上游项目和许可见 [Pillow](https://github.com/python-pillow/Pillow/blob/main/LICENSE)、[yt-dlp](https://github.com/yt-dlp/yt-dlp/blob/master/LICENSE) 和 [FFmpeg](https://ffmpeg.org/legal.html)。Windows 工具包含其内置 Python 组件的许可文件。
