# 本地模型接入（无 API key 方案）

这台机器没有 Anthropic / OpenAI / DeepSeek 的 key，所以 OpenCode 走**本地 Ollama**。
以下配置已经在这台机器上落地并实测可用，换机器时照抄即可。

## 1. 安装 Ollama

```powershell
# 安装包已放在 C:\Users\x\Desktop\资料模型\OllamaSetup.exe
Start-Process "C:\Users\x\Desktop\资料模型\OllamaSetup.exe" -ArgumentList '/VERYSILENT','/NORESTART' -Wait
# 启动服务（安装后不会自动常驻）
Start-Process "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe" -ArgumentList 'serve' -WindowStyle Hidden
```

## 2. 拉模型

```powershell
ollama pull qwen2.5-coder:1.5b   # 986 MB，1.5B 参数，代码向
```

实测速度（i7-5650U / 8 GB 内存 / 无独显）：**约 12 tok/s**，够跑小改动、读文件、写脚本；
再大的模型（7B 以上）在这台机器上会慢到不可用。

## 3. OpenCode 配置

写入 `C:\Users\x\.config\opencode\opencode.json`：

```json
{
  "$schema": "https://opencode.ai/config.json",
  "provider": {
    "ollama": {
      "npm": "@ai-sdk/openai-compatible",
      "name": "Ollama (local)",
      "options": { "baseURL": "http://127.0.0.1:11434/v1" },
      "models": { "qwen2.5-coder:1.5b": { "name": "Qwen2.5 Coder 1.5B (local)" } }
    }
  },
  "model": "ollama/qwen2.5-coder:1.5b"
}
```

验证：

```powershell
opencode models | Select-String ollama      # 应出现 ollama/qwen2.5-coder:1.5b
opencode run "用一句中文回答：1+1 等于几？"
```

## 4. 已知坑

| 现象 | 原因 | 处理 |
|---|---|---|
| `Database is not empty and has no session table` | `%USERPROFILE%\.local\share\opencode\opencode.db` 是半初始化的坏库 | 备份后删除该 db，重跑即重建（见 `.bak-20261222`） |
| `unable to find git executable in PATH`（gh 报） | 本机 Git 装在 `C:\Program Files\Git\cmd`，某些进程 PATH 还是旧的 | 临时 `$env:Path += ';C:\Program Files\Git\cmd'`，或新开终端 |
| 模型拉取慢 | 直连 ollama 官方 registry | 换时间段重试，或 `OLLAMA_HOST` 指向镜像；已拉下来的模型不受影响 |

## 5. 想升级到云模型时

```powershell
opencode providers login        # 选 Anthropic / OpenAI / DeepSeek，粘 key
# 然后改 opencode.json 的 "model" 字段即可，仓库代码不用动
```
