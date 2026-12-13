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
| 对象存储客户端 | `app/storage.py`：端点与密钥只从环境变量读取、服务端加密标记、桶禁公开读、键为 `org_id/site_id/visit_id/uuid` |
| 预签名下载 | `GET /api/sai/recordings/{id}/download-url`，10 分钟 TTL；仅上传人/主管/审计，其余 403 且**不生成 URL** |
| 清理定时任务 | `app/tasks/cleanup.py`：按 `retention_until` 扫到期、逐条删除、写 `cleanup_log`、失败不中断但最终非零退出并输出 ERROR 日志 |
| 测试与检查 | `tests/`（4 个 pytest 文件）、`checks/`（11 个检查脚本）、`tests/conftest.py` fixtures |
| 文档 | 本 README、`openapi.json` |

## 2. 目录

```
app/                     应用代码
  audio_format.py        文件头魔数判定
  models.py              sai_recording / sai_recording_part / cleanup_log
  storage.py             私有桶协议 + 本地桩 + ClientError 桩
  upload_sessions.py     分片会话（断点续传）
  presign.py             预签名（HMAC + 过期时间）
  iam.py                 S2-IAM 身份/主管关系桩
  routers/recordings.py  上传、状态推进、预签名下载
  tasks/cleanup.py       保留期清理任务
alembic/                 迁移 0001 / 0002
tests/                   conftest.py + 4 个 pytest 文件
checks/                  11 个检查脚本 + _harness.py + run_all.py
tools/render_text_png.ps1  把检查输出渲染成 PNG 的脚本
evidence/                检查脚本输出、离线迁移 SQL、3 张截图
openapi.json             由检查脚本 11 导出
test.log                 pytest 实跑输出
```

## 3. 运行与测试

```bash
# 依赖（Python 3.11+）
pip install -r requirements.txt

# 测试（默认 SQLite，不需要外部服务）
python -m pytest -v

# 11 个检查脚本
cd checks && python run_all.py

# 清理任务（系统 cron 每日调用即可）
python -m app.tasks.cleanup

# 迁移（PostgreSQL 16）
export SAI_DATABASE_URL=postgresql+psycopg://user:pass@host:5432/sai
alembic upgrade head

# 本地起服务
uvicorn app.main:app --port 8000
```

## 4. 环境变量

| 变量 | 说明 | 默认 |
| --- | --- | --- |
| `SAI_DATABASE_URL` | 数据库地址 | `sqlite:///./sai.db` |
| `SAI_STORAGE_ENDPOINT` / `SAI_STORAGE_ACCESS_KEY` / `SAI_STORAGE_SECRET_KEY` / `SAI_STORAGE_BUCKET` / `SAI_STORAGE_REGION` | 对象存储端点、密钥、桶、区域 | 端点与密钥默认空 |
| `SAI_STORAGE_SSE` | 服务端加密算法 | `AES256` |
| `SAI_STORAGE_LOCAL_ROOT` | 本地桶桩根目录 | `./var/storage` |
| `SAI_STORAGE_PUBLIC_READ` | 必须为 false，true 时拒绝启动 | `false` |
| `SAI_RECORDING_RETENTION_DAYS` | 转写完成后保留天数 | `30` |
| `SAI_PRESIGN_SECRET` | 预签名密钥（未设置时用仅限本地开发的默认值并告警） | — |
| `SAI_PRESIGN_TTL_SECONDS` | 预签名有效期 | `600` |
| `SAI_CLEANUP_LOG_PATH` | 清理任务 JSONL 日志路径 | `./var/logs/cleanup.jsonl` |
| `SAI_IAM_SUPERVISOR_MAP` | IAM 桩的主管关系 JSON | 空 |

## 5. 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/sai/visits/{visit_id}/recordings` | 上传分片。表单：`chunk`（文件）、`chunk_index`、`total_chunks`、`duration_sec`、可选 `upload_id`。未到齐返 200，到齐合并入库返 **202**；格式不符返 415 且不落库 |
| GET | `/api/sai/visits/{visit_id}/recordings/uploads/{upload_id}` | 断点续传查询，返回已收分片号 |
| POST | `/api/sai/recordings/{id}/transcribing` | 推进到 transcribing（转写本身属 S5-SAI-025） |
| POST | `/api/sai/recordings/{id}/transcribed` | 转写完成回调，写 `retention_until = now + 保留天数` |
| GET | `/api/sai/recordings/{id}/download-url` | 发放 10 分钟预签名链接；无权者 403 |
| GET | `/api/sai/recordings/{id}/download?token=...` | 校验预签名后回传对象 |
| GET | `/healthz` | 健康检查 |

## 6. 数据模型要点

- `sai_recording.status` 六态：`uploading / uploaded / transcribing / transcribed / failed / deleted`。
  订单原文只列了 5 态，合同摘要要求六态，第六态取 `failed`（合并后校验失败等不可恢复的上传失败）。**如需其它语义请告知，改动只涉及枚举与迁移。**
- `sai_recording_part`：`UniqueConstraint(upload_id, part_no)`，同一分片重复提交只做幂等确认。
- `cleanup_log`：每处理一条到期录音写一行，`result` 为 `ok` / `failed`，失败时 `error` 非空。
  该表的 `deleted_at` 表示**对象被删除的时刻**（`result=ok` 时非空），与其他业务表的软删除语义不同；本表只追加，不做软删除。
- 金额字段本单不涉及；所有配置与密钥只从环境变量读取。

## 7. 对接点（当前为桩）

| 依赖 | 当前实现 | 替换位置 |
| --- | --- | --- |
| S2-IAM 身份/角色/数据范围 | `HeaderIAMStub`（请求头 + `SAI_IAM_SUPERVISOR_MAP`）、测试用 `StaticIAMStub` | `app/main.py` 的 `iam_factory`；`app/iam.py` 的 `can_download` |
| 对象存储 | `LocalPrivateBucket`（本地目录桩，**只写 SSE 标记，不做真加密**）；删除失败用同形的 `ClientError` 桩注入 | `app/main.py` 与 `app/tasks/cleanup.py` 中构造 bucket 处；真实实现需满足 `PrivateBucket` 协议并改用 multipart upload |
| 预签名 | 本地 HMAC-SHA256 + 过期时间（语义等价于对象存储预签名 URL） | `app/presign.py`；接入真实桶后改为存储服务签发 |
| 转写服务（S5-SAI-025） | 不含；本单只把 status 推进到 `transcribing` | `POST /recordings/{id}/transcribing` 由转写侧调用 |

客户若要用真实桶联调，需提供桶端点、密钥与桶名（可后补）。

## 8. 证据与限制

以下均为本机实际运行产物，路径相对仓库根：

| 合同证据 | 产物 | 状态 |
| --- | --- | --- |
| pytest failures/errors/skipped 均 0 且 tests>0 | `test.log`（34 passed, 0 failed, 0 skipped） | 已产出 |
| 伪装文件返 415 且记录数 0 | `evidence/03_check_upload_fake_415.txt` | 已产出 |
| 真实 mp3 返 202 且记录数 1 | `evidence/04_check_upload_mp3_202.txt` | 已产出 |
| 3 到期 + 2 未到期，退出码 0，cleanup_log 3 条 ok 且 deleted_at 非空 | `evidence/09_check_cleanup_due.txt`（子进程实跑） | 已产出 |
| 第 2 条删除抛 ClientError：1/3 deleted、2 保持原状、cleanup_log failed 且 error 非空、退出码 1、ERROR 日志含 object_key | `evidence/10_check_cleanup_failure.txt`（子进程实跑） | 已产出 |
| 第四人 403 且无预签名字段 | `evidence/07_check_presign_forbidden.txt` | 已产出 |
| 上传人/主管/审计 200 且过期差 590–610 秒 | `evidence/08_check_presign_ttl.txt` | 已产出 |
| 3 张截图，宽 ≥1440 且 md5 互异 | `evidence/screenshots/*.png`（1600 宽，md5 互异） | 已产出，**但为本地渲染** |
| 分片续传与 `(upload_id, part_no)` 唯一索引 | `evidence/05_check_chunk_resume.txt` | 已产出 |
| 对象键与桶禁公开读、SSE 标记 | `evidence/06_check_object_key_sse.txt` | 已产出 |

### 未能验证的部分（如实说明）

1. **未在 PostgreSQL 16 上实跑**。本机 PostgreSQL 16 已安装但服务未运行（沙箱不能监听端口），也没有 psycopg 驱动。
   测试与检查全部使用 SQLite；迁移只做了**离线 SQL 生成**（`evidence/alembic_offline.sql`，`alembic upgrade head --sql`，退出码 0）。
   复现真库验证：`SAI_DATABASE_URL=postgresql+psycopg://user:pass@host:5432/sai alembic upgrade head`，然后把同一套测试的 `SAI_DATABASE_URL` 指向该库重跑。
   注意：0002 用 `ALTER TYPE ... ADD VALUE` 新增 `failed`，需 PostgreSQL 12+（本单目标 PG16 满足）。
2. **未在真实对象存储上跑过**。本环境没有 boto3，也没有任何对象存储服务；`LocalPrivateBucket` 只写 SSE 标记，**没有任何真实加密**。
   服务端加密、桶禁公开读、预签名 URL 的真实行为需在客户桶上复验。
3. **截图是本地渲染的输出图，不是设备照片**。环境没有浏览器也没有 Pillow，`tools/render_text_png.ps1` 用 GDI+ 把检查脚本的真实输出文本渲染成 PNG；
   过长行会在右侧被裁切，内容以 `evidence/*.txt` 原文为准。
4. 清理任务的定时调度未接系统 cron（属 S2-INFRA），本单只提供可执行入口与退出码约定。
5. 保留期删除只删原始录音对象；转写稿随拜访记录保留，不在本单范围。

## 9. 交付方式

按我方规则以 **GitHub 公开仓库** 交付（合同原文写的是私有仓库 + 邀请审核，此处按我方规则执行，特此说明）。
仓库内不含任何密钥、客户名称或真实数据。
