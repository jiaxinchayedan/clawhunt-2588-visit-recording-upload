# S5-SAI-024 拜访录音分片上传、加密存储与保留期自动清理

会员空间平台 · 招商 AI 模块。本仓库只包含本工单范围：录音分片上传、对象存储、预签名下载、保留期清理任务。
**演示数据全部虚构**（org-demo / site-demo / visit-demo / user-*），交付物中不含任何客户名称或真实个人信息。

## 1. 交付范围

| 合同项 | 实现 |
| --- | --- |
| 分片上传 `POST /api/sai/visits/{visit_id}/recordings` | `app/routers/recordings.py`；每片 ≤ 5 MB，按 `upload_id` + 已收分片号断点续传；`(upload_id, part_no)` 唯一索引防重传 |
| 格式校验 | `app/audio_format.py`：只读文件头前 12 字节魔数判定 mp3 / m4a / wav / aac（m4a 按偏移 4 的 `ftyp`），**不看扩展名** |
| `sai_recording` 表 | `app/models.py`：visit_id / object_key / duration_sec / size_bytes / format / sha256 / status 六态 / retention_until / uploader_id / supervisor_id + 统一七列 |
| `cleanup_log` 表与迁移 | `app/models.py` + `alembic/versions/0002_contract_fields.py` |
| 对象存储客户端 | `app/storage.py` 的 `S3PrivateBucket`（boto3，S3 兼容）：端点与密钥只从环境变量 `SAI_STORAGE_ENDPOINT` / `SAI_STORAGE_ACCESS_KEY` / `SAI_STORAGE_SECRET_KEY` 读取；上传开启服务端加密（SSE-S3 或 SSE-KMS）；启动时核对桶策略与 ACL，发现公开读即拒绝；对象键为 `org_id/site_id/visit_id/uuid`。`LocalPrivateBucket` 是本地文件系统桩，只用于测试与本地开发 |
| 预签名下载 | `GET /api/sai/recordings/{id}/download-url`，10 分钟 TTL，链接由**存储服务签发**（响应 `issued_by=storage`）；仅上传人/主管/审计，其余 403 且**不生成 URL** |
| 清理定时任务 | `app/tasks/cleanup.py`：按 `retention_until` 扫到期、逐条删除对象、写 `cleanup_log`、失败不中断但最终非零退出并输出 ERROR 日志 |
| 测试与检查 | `tests/`（6 个 pytest 文件）、`checks/`（13 个检查脚本） |
| 文档 | 本 README、`openapi.json` |

## 2. 目录

```
app/                     应用代码
  audio_format.py        文件头魔数判定
  config.py              配置：密钥只从环境变量读取，缺失即启动失败
  models.py              sai_recording / sai_recording_part / cleanup_log
  storage.py             私有桶协议 + S3 兼容客户端 + 本地桩 + 桶工厂 build_bucket
  upload_sessions.py     分片会话（断点续传）
  presign.py             接口内 HMAC 令牌（只在本地桩路径使用）
  iam.py                 S2-IAM 身份/主管关系桩
  routers/recordings.py  上传、状态推进、预签名下载
  tasks/cleanup.py       保留期清理任务
alembic/                 迁移 0001 / 0002
tests/                   conftest.py + 6 个 pytest 文件（test_s3.py 需真实 S3 服务）
checks/                  13 个检查脚本 + _harness.py + run_all.py
tools/render_text_png.ps1  把检查输出渲染成 PNG 的脚本
evidence/                检查脚本输出、离线迁移 SQL、4 张截图
evidence-server/         PostgreSQL 16 + S3 兼容服务上的实跑日志
openapi.json             由检查脚本 11 导出
test.log                 本地 pytest 实跑输出（SQLite + 本地桩）
```

本机交付目录里 `evidence-server/` 与 `repo/` 平级，推送仓库时放在仓库根目录。

## 3. 运行与测试

```bash
# 依赖（Python 3.11+）
pip install -r requirements.txt

# 默认：SQLite + 本地桩，不需要外部服务
python -m pytest -v
cd checks && python run_all.py

# PostgreSQL 16：先 alembic upgrade head，再跑全部用例
export SAI_DATABASE_URL=postgresql+psycopg://user:pass@host:5432/sai
alembic upgrade head
export SAI_TEST_DATABASE_URL=$SAI_DATABASE_URL
python -m pytest -v -s     # 夹具核对 alembic_version 已是 head；每个用例前清空三张业务表

# 真实 S3 兼容服务（MinIO / 阿里云 OSS / AWS S3 等）：同一套用例与检查脚本改连存储服务
export SAI_TEST_STORAGE_ENDPOINT=http://127.0.0.1:9000
export SAI_TEST_STORAGE_ACCESS_KEY=...
export SAI_TEST_STORAGE_SECRET_KEY=...
python -m pytest -v -s     # 每个会话建独立桶，结束后删除
cd checks && python run_all.py   # 13 号检查在真实服务上实跑上传、下载与清理

# 清理任务（系统 cron 每日调用即可）
python -m app.tasks.cleanup

# 起服务：密钥与存储端点必须来自环境变量，未设置 SAI_PRESIGN_SECRET 会启动失败
export SAI_PRESIGN_SECRET=$(python -c "import secrets; print(secrets.token_urlsafe(32))")
export SAI_STORAGE_ENDPOINT=... SAI_STORAGE_ACCESS_KEY=... SAI_STORAGE_SECRET_KEY=... SAI_STORAGE_BUCKET=sai-recordings
uvicorn app.main:app --port 8000
```

`SAI_TEST_DATABASE_URL` 只供测试与检查脚本使用，它们会清空三张业务表；应用本身读 `SAI_DATABASE_URL`。

## 4. 环境变量

| 变量 | 说明 | 默认 |
| --- | --- | --- |
| `SAI_DATABASE_URL` | 数据库地址 | `sqlite:///./sai.db` |
| `SAI_PRESIGN_SECRET` | 接口内 HMAC 令牌的密钥（本地桩路径使用）。**必填，未设置或为空时启动即报错** | 无默认值 |
| `SAI_STORAGE_ENDPOINT` / `SAI_STORAGE_ACCESS_KEY` / `SAI_STORAGE_SECRET_KEY` | 对象存储端点与密钥；三者必须同时设置或同时不设置，只设一部分会启动失败 | 空（不设则用本地桩并打 WARNING） |
| `SAI_STORAGE_BUCKET` | 桶名 | `sai-recordings` |
| `SAI_STORAGE_REGION` | 区域 | `cn-north-1` |
| `SAI_STORAGE_SSE` | 服务端加密算法：`AES256`（SSE-S3）或 `aws:kms`（SSE-KMS） | `AES256` |
| `SAI_STORAGE_SSE_KMS_KEY_ID` | `aws:kms` 时可指定 KMS 密钥 ID | 空 |
| `SAI_STORAGE_LOCAL_ROOT` | 本地桩根目录 | `./var/storage` |
| `SAI_STORAGE_PUBLIC_READ` | 必须为 false，true 时拒绝启动 | `false` |
| `SAI_RECORDING_RETENTION_DAYS` | 转写完成后保留天数 | `30` |
| `SAI_PRESIGN_TTL_SECONDS` | 预签名有效期 | `600` |
| `SAI_CLEANUP_LOG_PATH` | 清理任务 JSONL 日志路径 | `./var/logs/cleanup.jsonl` |
| `SAI_IAM_SUPERVISOR_MAP` | IAM 桩的主管关系 JSON | 空 |
| `SAI_TEST_DATABASE_URL` | 测试/检查用的 PostgreSQL 地址；不设则用 SQLite | 空 |
| `SAI_TEST_STORAGE_ENDPOINT` / `SAI_TEST_STORAGE_ACCESS_KEY` / `SAI_TEST_STORAGE_SECRET_KEY` | 测试/检查用的 S3 兼容服务；不设则用本地桩 | 空 |
| `SAI_TEST_STORAGE_REGION` / `SAI_TEST_STORAGE_SSE` | 测试/检查用的区域与加密算法 | `us-east-1` / `AES256` |

## 5. 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/sai/visits/{visit_id}/recordings` | 上传分片。表单：`chunk`（文件）、`chunk_index`、`total_chunks`、`duration_sec`、可选 `upload_id`。未到齐返 200，到齐合并入库返 **202**；格式不符返 415 且不落库 |
| GET | `/api/sai/visits/{visit_id}/recordings/uploads/{upload_id}` | 断点续传查询，返回已收分片号 |
| POST | `/api/sai/recordings/{id}/transcribing` | 推进到 transcribing（转写本身属 S5-SAI-025） |
| POST | `/api/sai/recordings/{id}/transcribed` | 转写完成回调，写 `retention_until = now + 保留天数` |
| GET | `/api/sai/recordings/{id}/download-url` | 发放 10 分钟预签名链接；无权者 403。响应含 `url`、`expires_at`、`expires_in`、`issued_by`（`storage` = 存储服务签发，`api` = 本地桩路径的接口内令牌） |
| GET | `/api/sai/recordings/{id}/download?token=...` | 本地桩路径：校验接口内 HMAC 令牌后回传对象。接了真实桶时客户端直接用存储服务签发的链接下载，不走这个接口 |
| GET | `/healthz` | 健康检查 |

## 6. 数据模型要点

- `sai_recording.status` 六态：`uploading / uploaded / transcribing / transcribed / failed / deleted`。
  订单原文只列了 5 态，本实现另加 `failed` 态（合并后校验失败等不可恢复的上传失败）。**如需其它语义请告知，改动只涉及枚举与迁移。**
- `sai_recording_part`：`UniqueConstraint(upload_id, part_no)`，同一分片重复提交只做幂等确认。
- `cleanup_log`：每处理一条到期录音写一行，`result` 为 `ok` / `failed`，失败时 `error` 非空。
  该表的 `deleted_at` 表示**对象被删除的时刻**（`result=ok` 时非空），与其他业务表的软删除语义不同；本表只追加，不做软删除。
- 金额字段本单不涉及；所有配置与密钥只从环境变量读取。

## 7. 对接点

| 依赖 | 当前实现 | 替换位置 |
| --- | --- | --- |
| S2-IAM 身份/角色/数据范围 | `HeaderIAMStub`（请求头 + `SAI_IAM_SUPERVISOR_MAP`）、测试用 `StaticIAMStub`（**仍为接口桩**） | `app/main.py` 的 `iam_factory`；`app/iam.py` 的 `can_download` |
| 对象存储 | `S3PrivateBucket`（boto3）：服务端加密、存储服务签发预签名链接、启动时核对桶非公开读；删除失败统一翻译成 `app.storage.ClientError` | `app/storage.py` 的 `build_bucket`（应用与清理任务都走它）；换云厂商只需改 `SAI_STORAGE_ENDPOINT` 与区域 |
| 预签名 | 存储服务签发（`S3PrivateBucket.presign_get`）；本地桩路径用接口内 HMAC 令牌（`app/presign.py`） | — |
| 转写服务（S5-SAI-025） | 不含；本单只把 status 推进到 `transcribing` | `POST /recordings/{id}/transcribing` 由转写侧调用 |

## 8. 证据与限制

以下均为实际运行产物，路径相对仓库根：

| 合同证据 | 产物 | 状态 |
| --- | --- | --- |
| pytest（SQLite + 本地桩） | `test.log`（43 passed, 7 skipped；跳过的 7 条是需真实 S3 服务的用例） | 已产出 |
| PostgreSQL 16：空库 → `alembic upgrade head` → `current` = `0002_contract_fields (head)`，含表、枚举与 `(upload_id, part_no)` 唯一索引 | `evidence-server/01_pg16_alembic_upgrade_head.log` | 已产出 |
| PostgreSQL 16 全部用例（存储用本地桩） | `evidence-server/02_pytest_pg16_stub.log`（43 passed, 7 skipped） | 已产出 |
| PostgreSQL 16 + S3 兼容服务全部用例 | `evidence-server/03_pytest_pg16_s3.log`（48 passed, 2 skipped；跳过的 2 条是只适用于本地令牌路径的用例） | 已产出 |
| 13 个检查脚本（PostgreSQL 16 + S3 兼容服务） | `evidence-server/04_checks_pg16_s3.log`、`evidence/*.txt`（13 个 RESULT 全 PASS） | 已产出 |
| 真实 uvicorn + curl：分片上传、服务端加密、存储服务签发链接下载、篡改签名 403、第四人 403、清理任务删除对象 | `evidence-server/06_e2e_uvicorn_curl.log` | 已产出 |
| S3 兼容服务版本与上游 MinIO 发行渠道实测 | `evidence-server/07_s3_service.log` | 已产出 |
| 各步退出码汇总 | `evidence-server/05_summary.log` | 已产出 |
| 4 张截图（宽 1600） | `evidence/screenshots/*.png` | 已产出，**但为本地渲染** |

### 需要如实说明的地方

1. **实跑用的 S3 兼容服务是 pgsty/silo，不是上游 MinIO。** 2026-12-19 实测：`dl.min.io` 返回 410（页面写明
   开源服务端已归档、不再提供下载），本机到 Docker Hub 连接超时、quay 拒绝匿名拉取（`evidence-server/07_s3_service.log`）。
   Silo 是 MinIO 服务端的社区分支，S3 API 与 `MINIO_*` 环境变量一致，版本 RELEASE.2026-12-16T00-00-00Z。
   **客户自有云账号下的真实桶（阿里云 OSS / AWS S3 等）上没有实跑**，接入时按同一套用例与检查脚本复验即可。
2. **服务端加密的验证方式。** 存储服务 `HEAD` 回报 `ServerSideEncryption: AES256`；另外在 Silo 数据目录里
   搜索上传内容中的明文标记，加密对象命中 0 个文件，同样内容不加密写入对照桶命中 1 个文件
   （`evidence-server/06_e2e_uvicorn_curl.log` 第 4、5 步）。本地验证用的 KMS 主密钥是静态密钥
   （`MINIO_KMS_SECRET_KEY`），生产应接客户 KMS（`SAI_STORAGE_SSE=aws:kms` + `SAI_STORAGE_SSE_KMS_KEY_ID`）。
3. **本地桩不做加密。** `LocalPrivateBucket` 只写 SSE 标记、不签发存储链接；未配置 `SAI_STORAGE_ENDPOINT` 时
   应用会打 WARNING 并退回本地桩，测试与本地开发之外不要这样部署。
4. **分片在桶里按「每片一个对象 + 一个 meta.json」存放**（不是 S3 multipart upload API）；
   合并后的整文件由 boto3 托管传输上传（超过阈值自动走 multipart）。
5. **S3 客户端固定用 path-style 寻址**（`app/storage.py` 的 `_make_s3_client`，MinIO 与阿里云 OSS 都支持）。
   若客户桶只接受 virtual-host 风格，需要改这一处的 `addressing_style`。
6. **S2-IAM 仍是接口桩**（`HeaderIAMStub` / `StaticIAMStub`）。
7. **清理任务的定时调度未接系统 cron**（属 S2-INFRA），本单只提供可执行入口与退出码约定。
8. **截图是本地渲染的输出图，不是设备照片**：`tools/render_text_png.ps1` 用 GDI+ 把检查脚本的真实输出文本
   渲染成 PNG，过长行会在右侧被裁切，内容以 `evidence/*.txt` 原文为准。
9. 保留期删除只删原始录音对象；转写稿随拜访记录保留，不在本单范围。

## 9. 交付方式

按我方规则以 **GitHub 公开仓库** 交付（合同原文写的是私有仓库 + 邀请审核，此处按我方规则执行，特此说明）。
仓库内不含任何密钥、客户名称或真实数据；本轮实跑日志里的数据库口令、预签名凭证与签名已脱敏，
上一轮日志（`evidence-server/previous-submission/`）里的预签名密钥占位值也已打码。
