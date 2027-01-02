# WhatsApp 渠道部署

本文涉及的 `scripts/` 命令需要先从内部渠道取得对应的本地运维脚本。

新服务器上从零把 WhatsApp 接通的完整步骤。

底座是 **Evolution API**（Baileys，走真实手机号扫码，不需要 Meta 开发者
账号）。另一条 Meta Cloud API 的路（`api_type: "cloud_api"`）代码也在，
但这份文档只走 Evolution。

**这一版支持的消息类型**：文本、图片、语音，双向。

语音靠 **ffmpeg** 在两个方向各转一次码：入口 WhatsApp 的 ogg/opus →
wav → SenseVoice ASR；出口 MiniMax 的裸 PCM → ogg/opus →
Evolution `sendWhatsAppAudio`。微信那条路仍然是 silk，两边共用同一份 PCM
和同一套 ASR，只是容器不同（`agent/tool/voice.audio_format_for_platform`）。

**没装 ffmpeg 时不会崩**：出口降级成文本发出去，入口丢弃并记日志。

---

## 0. 前置

- Docker + Docker Compose（跑 Evolution API 和它的 Postgres）
- MongoDB
- **ffmpeg**（语音双向转码；`apt install --no-install-recommends ffmpeg`）
- 一个**能收短信/接电话的真实 WhatsApp 号**给机器人用，和你自己的号分开
- 主服务本体的依赖已经装好（`.venv` + requirements.txt）

端口占用：Evolution API `8082`，它的 Postgres `5434`，Coke 的 webhook `8081`。
**三者同机时 webhook 填 `http://127.0.0.1:8081/...` 就够了**，不需要公网
地址，也就不用开安全组——填公网 IP 会让流量绕出去再回来。

### 内存

这一套至少要 **1.5 GB** 才舒服：MongoDB(~400M) + Evolution/Node(~300M)
+ Postgres(~100M) + Coke worker(~400M/个)。小机器上必须做三件事，
否则起来就 OOM：

```bash
# 1) 加 swap
fallocate -l 4G /swapfile && chmod 600 /swapfile && mkswap /swapfile
swapon /swapfile && echo "/swapfile none swap sw 0 0" >> /etc/fstab
sysctl -w vm.swappiness=20

# 2) 压 MongoDB 缓存（/etc/mongod.conf）
#    storage:
#      wiredTiger:
#        engineConfig:
#          cacheSizeGB: 0.25

# 3) 压 worker 数（.env）
#    AGENT_WORKERS=1
```

容器侧的内存上限放在 `docker-compose.override.yml` 里（不进仓库，
按机器写）。

---

## 1. 配 .env

```bash
WHATSAPP_EVOLUTION_API_BASE=http://127.0.0.1:8082
WHATSAPP_EVOLUTION_API_KEY=<自己生成一串随机串，openssl rand -hex 24>
WHATSAPP_EVOLUTION_INSTANCE=coke
# Evolution 用的是 network_mode: host，和 Coke 同机，走回环就行。
# 只有 Evolution 跑在别的机器上时才需要填公网地址（并开安全组）。
WHATSAPP_EVOLUTION_WEBHOOK_URL=http://127.0.0.1:8081/webhook/whatsapp

AGENT_WORKERS=1   # 小内存机器
```

图片入口还要 `ARK_API_KEY`（视觉模型）。没有它图片会降级成
`[图片识别失败]`，文本不受影响。

## 2. 起 Evolution API

```bash
./start.sh --start-evolution
```

自证它活着（**别信"启动成功"这四个字，看数字**）：

```bash
curl -s http://localhost:8082 | head -c 200
```

## 3. 创建实例并扫码登录

```bash
source .env
curl -X POST "http://localhost:8082/instance/create" \
  -H "apikey: $WHATSAPP_EVOLUTION_API_KEY" \
  -H "Content-Type: application/json" \
  -d "{\"instanceName\":\"$WHATSAPP_EVOLUTION_INSTANCE\",\"qrcode\":true,\"integration\":\"WHATSAPP-BAILEYS\"}"
```

返回里带二维码（base64）。用机器人那台手机的 WhatsApp →
设置 → 已关联的设备 → 关联设备，扫它。

确认已连上：

```bash
curl -s -H "apikey: $WHATSAPP_EVOLUTION_API_KEY" \
  "http://localhost:8082/instance/connectionState/$WHATSAPP_EVOLUTION_INSTANCE"
# 期望 state: "open"
```

> **注意 v1/v2 路径差异**：Evolution v2.x 的端点**没有** `/v1/` 前缀。
> `EvolutionAdapter.API_PREFIX` 默认是空串就是为了这个；如果你部署的是
> v1.x，把它改回 `"v1"`。写错的表现不是报错，是**消息静默发不出去**
> （`send_text` 把非 200 吞成 `return False`）。

## 4. 打开 Coke 侧的开关

`conf/config.json`：

```json
"whatsapp": {
  "enabled": true,
  ...
}
```

## 5. 给角色绑 WhatsApp 号

**这一步不能跳。** `MessageAcquirer` 取件时要求
`character["platforms"]["whatsapp"]` 存在（`message_processor.py:329`），
缺了只留一行 warning，消息会一直 pending 到过期——不报任何错。

角色名必须和两处对上：`conf/config.json` 的 `default_character_alias`，
以及 `agent/prompt/character/CHARACTER_PROMPTS` 的 key（对不上她就没有人设）。

```bash
# 全新部署（空库）：建角色 + 绑号
.venv/bin/python scripts/whatsapp_seed_character.py --number 8613900139000

# 已有角色只补绑
.venv/bin/python scripts/whatsapp_bind_character.py --number 8613900139000

# 只读检查（两个脚本不带 --number 都是只读）
.venv/bin/python scripts/whatsapp_seed_character.py
```

两个脚本写完都会**读回来自证**，打印实际落库的值。

## 6. 起服务

```bash
bash agent/runner/agent_start.sh
```

`agent_runner.main()` 里的 `run_whatsapp_channel()` 会同时拉起：
- webhook 服务器（`0.0.0.0:8081`，入口）
- `WhatsAppOutputWorker`（出口轮询）

自证：

```bash
curl -s http://localhost:8081/health
# 期望看到 adapters 里有 whatsapp，且 running: true
```

## 7. 端到端验证

### 不用扫码也能验证大半条路

> **⚠ 只在实例还没扫码时用这一招。**
> 一旦实例是 `open`，出口 worker 会把她的回复**真的发出去**——发给
> payload 里 `remoteJid` 写的那个号。下面例子里的 `8613800138000` 是个
> 合法号段，很可能是个真人。给陌生人发一条"在的在的"不是测试，是骚扰。
> 实例已连接后，请改用下面的「真号验证」。

给 webhook 端点直接打一条合成的 Evolution 消息，就能验证
**webhook → 解析 → 建档 → 落库 → worker 取件 → LLM → outputmessages**
整条链路——只有最后"发给 Evolution"那一跳需要真的扫过码。

```bash
# 先打条数自证坐标
mongosh mymongo --quiet --eval 'db.inputmessages.countDocuments({platform:"whatsapp"})'

curl -s -X POST http://127.0.0.1:8081/webhook/whatsapp \
  -H "Content-Type: application/json" -d '{
  "event": "messages.upsert",
  "instance": "coke",
  "data": {
    "key": {"remoteJid": "8613800138000@s.whatsapp.net", "fromMe": false, "id": "SYNTHETIC_TEST_1"},
    "pushName": "合成测试",
    "message": {"conversation": "在吗"},
    "messageTimestamp": '"$(date +%s)"'
  }
}'

# 期望：条数 +1，status 很快从 pending 变 handled，
# 然后 outputmessages 里出现她的回复
mongosh mymongo --quiet --eval 'db.outputmessages.find({platform:"whatsapp"},{message:1,status:1}).toArray()'
```

没扫码时 outputmessages 会停在 `failed`（Evolution 拒绝在未连接的实例上
发送）——**这正是对的**：说明出口 worker 取件、投递、落状态这一路都在跑。

用完记得清理合成数据（inputmessages / outputmessages / users /
conversations / relations / embeddings 六张表）。

### 真号验证

用另一个号给机器人发一条 "在吗"，然后：

```bash
# 入口：消息进库了吗
mongosh --quiet --eval 'db.inputmessages.find({platform:"whatsapp"}).sort({input_timestamp:-1}).limit(3).toArray()'

# 出口：回复发出去了吗（status 应该从 pending 变 handled）
mongosh --quiet --eval 'db.outputmessages.find({platform:"whatsapp"}).sort({expect_output_timestamp:-1}).limit(3).toArray()'
```

---

## 排查：消息进来了但她不回

按管道顺序查，每一步都有各自的静默失败：

**第一件事永远是查 Evolution 那边到底登记没登记我们的 webhook**——
这是最贵的一种静默失败：服务各项体征全绿（health 200、adapter
running、出口 worker 在跑），只是 Evolution 压根不往这边推消息。

```bash
source .env
curl -s -H "apikey: $WHATSAPP_EVOLUTION_API_KEY" \
  "$WHATSAPP_EVOLUTION_API_BASE/webhook/find/$WHATSAPP_EVOLUTION_INSTANCE"
# 期望：{"url":"http://127.0.0.1:8081/webhook/whatsapp","enabled":true,
#        "events":[...,"MESSAGES_UPSERT",...]}
# 返回 null = 没登记，消息永远到不了
```

| 现象 | 查哪 | 常见原因 |
|---|---|---|
| `inputmessages` 里连记录都没有 | `webhook/find` 返回 null | Evolution 没登记回调；或 instance 掉线（查 connectionState）|
| 有记录但 `status` 一直 `pending` | 角色绑定 | `platforms.whatsapp` 没绑（走第 5 步） |
| 有记录，`from_user` 是 null | 用户建档 | 不该发生了——旧代码的 bug，现在入口会建档 |
| `outputmessages` 有 `pending` 不动 | 出口 worker | `whatsapp.enabled` 是 false，或 worker 没起来 |
| `outputmessages` 直接变 `failed` | Evolution | 看日志里的 HTTP 状态；多半是 `/v1/` 前缀或 instance 掉线 |

**每一步都先打条数自证坐标，别信"跑成功了"**（`CLAUDE.md` 观察点纪律）。

## 进程管理

`agent_start.sh` 用的是 nohup，**扛不住重启**。生产上用 systemd：

```ini
# /etc/systemd/system/coke.service
[Unit]
After=network-online.target mongod.service docker.service
Wants=network-online.target
Requires=mongod.service

[Service]
Type=simple
WorkingDirectory=/opt/coke
EnvironmentFile=/opt/coke/.env
ExecStart=/opt/coke/.venv/bin/python agent/runner/agent_runner.py
Restart=always
RestartSec=10
StandardOutput=append:/opt/coke/agent/runner/agent.log
StandardError=append:/opt/coke/agent/runner/agent.log
MemoryMax=500M          # 小机器上兜底：超了重启，别把 mongod 拖死
MemorySwapMax=1G

[Install]
WantedBy=multi-user.target
```

```bash
systemctl enable --now coke
systemctl status coke
```

> 检查是否在跑时**别写 `systemctl is-active coke | grep active`**——
> `inactive` 里就含 `active`，这个检查永远为真。用 `grep -qx active`。
> 同理 `pkill -f agent_runner.py` 会匹配到包裹它的 `bash -c`（那行命令里
> 就有这个字符串），把自己杀掉；用独立脚本文件，或改成
> `pkill -f "runner/agent_runner"`。

## 停

```bash
systemctl stop coke
docker compose -f docker-compose.evolution.yml down
```
