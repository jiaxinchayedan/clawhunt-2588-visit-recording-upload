## 做了什么

按订单 S5-SAI-024 交付拜访录音的分片上传与生命周期管理。代码与证据在 `repo/`，PostgreSQL 16 + S3 兼容服务上的实跑日志在 `evidence-server/`。

- 分片上传接口 `POST /api/sai/visits/{visit_id}/recordings`：每片 ≤5 MB，按 `upload_id` + 已收分片号断点续传，`(upload_id, part_no)` 唯一索引防重传；单文件 ≤500 MB、时长 ≤180 分钟（`repo/app/routers/recordings.py`）。
- 格式校验只读文件头前 12 字节魔数（m4a / mp3 / wav / aac），扩展名不参与判定（`repo/app/audio_format.py`）。
- `sai_recording`、`sai_recording_part`、`cleanup_log` 三张表的模型与 Alembic 迁移 0001、0002（`repo/app/models.py`、`repo/alembic/versions/`）。
- 对象存储：`repo/app/storage.py:201` 的 `S3PrivateBucket`（boto3）用 `SAI_STORAGE_ENDPOINT` / `SAI_STORAGE_ACCESS_KEY` / `SAI_STORAGE_SECRET_KEY` 连接私有桶；上传带 `ServerSideEncryption`（`AES256` 或 `aws:kms`）；启动时 `_verify_private_bucket()`（`:248`）核对桶策略与 ACL，发现公开读即拒绝启动；对象键为 `org_id/site_id/visit_id/uuid`，不含人名或企业名。应用与清理任务都经 `build_bucket()`（`:479`）取桶；未配端点时退回本地桩并打 WARNING。
- 预签名下载 `GET /api/sai/recordings/{recording_id}/download-url`：链接由存储服务签发、10 分钟有效（`repo/app/routers/recordings.py:346`，`repo/app/storage.py:361`），接 S3 兼容服务时响应 `issued_by=storage`（本地桩路径为 `api`）；仅上传人、其主管与审计角色，其余 403 且不生成链接。
- 保留期清理任务 `python -m app.tasks.cleanup`：转写完成后按 `SAI_RECORDING_RETENTION_DAYS`（默认 30）写 `retention_until`，逐条删除对象并写 `cleanup_log`。
- S2-IAM 以接口桩提供（`HeaderIAMStub`），替换位置见 `repo/README.md` 第 7 节。
- 测试与证据：6 个 pytest 文件、13 个检查脚本、`repo/evidence/` 输出与 4 张截图、`repo/openapi.json`、README。

实跑环境：Python 3.12.3 + PostgreSQL 16.16 + pgsty/silo RELEASE.2026-12-16T00-00-00Z（S3 兼容服务）；仓库另附本地开发态运行记录 `repo/test.log`。演示数据全部虚构（org-demo / site-demo / visit-demo / user-*），仓库内不含密钥、客户名称或真实数据。

## 逐条验收对照

1) 把 txt 文件改成 mp3 扩展名上传被拒绝，返回 415
   怎么满足：首片上传时读文件头前 12 字节判定格式，识别不出即返回 415，且在建记录之前拒绝，不落库。
   证据：`repo/app/audio_format.py`、`repo/app/routers/recordings.py`、`repo/tests/test_upload.py::test_txt_renamed_to_mp3_is_rejected_with_415`（PostgreSQL 16 + S3 上 PASSED，见 `evidence-server/03_pytest_pg16_s3.log`）、`repo/evidence/03_check_upload_fake_415.txt`（HTTP 415、该拜访录音记录数 = 0）。

2) 到期录音在定时任务运行后被删除，状态为 deleted，清理日志有记录
   怎么满足：任务筛选 `retention_until <= now` 且未删除的录音，逐条删除对象、置 `status=deleted`、写 `cleanup_log(result=ok, deleted_at 非空)`。
   证据：`repo/app/tasks/cleanup.py`、`repo/tests/test_cleanup.py::test_expired_recording_is_deleted_and_logged`（PASSED）；`repo/evidence/09_check_cleanup_due.txt`（子进程实跑：3 条到期全部 deleted、2 条未到期保持 transcribed、cleanup_log 新增 3 条 ok、退出码 0）；`evidence-server/06_e2e_uvicorn_curl.log` 第 9、10 步（先把该录音的保留期改到过去时间再跑清理任务；真实存储服务上对象被删除、status=deleted、cleanup_log result=ok、清理后预签名链接返回 404）。

3) 模拟对象存储删除失败时产生告警日志，任务退出码非零
   怎么满足：删除抛异常时写 ERROR 级 `ALERT` 日志（含 recording_id 与 object_key）、写 `cleanup_log(result=failed, error 非空)`、该条保持原状态并继续处理后续条目，批次结束返回退出码 1。
   证据：`repo/app/tasks/cleanup.py`、`repo/tests/test_cleanup.py::test_delete_failure_alerts_and_keeps_status` 与 `::test_delete_failure_raises_non_zero_exit`（PASSED）；`repo/evidence/10_check_cleanup_failure.txt`（第 2 条抛 ClientError：第 1、3 条 deleted、第 2 条保持 transcribed、result=failed 且 error 非空、ERROR 日志含 object_key、进程退出码 1）。

4) 非上传人、非主管、非审计角色请求下载链接返回 403
   怎么满足：`can_download` 只放行同一 org 的上传人、其主管与 auditor，其余一律 403，且在签发之前拒绝，响应不含任何预签名字段。
   证据：`repo/app/iam.py`、`repo/app/routers/recordings.py`、`repo/tests/test_presign.py::test_stranger_gets_403_without_presigned_fields`（PASSED）；`repo/evidence/07_check_presign_forbidden.txt`；`evidence-server/06_e2e_uvicorn_curl.log` 第 6 步（第四人 403，上传人 / 主管 / 审计均 200）。

## 三项退回意见的对应实现

1) 对象存储：`repo/app/storage.py:201` 的 `S3PrivateBucket`（boto3）用 `SAI_STORAGE_ENDPOINT` / `SAI_STORAGE_ACCESS_KEY` / `SAI_STORAGE_SECRET_KEY` 连接私有桶；上传开启服务端加密；下载链接由存储服务签发（`presign_get`，`:361`）、10 分钟有效；`LocalPrivateBucket` 保留给测试用。实跑证据：`evidence-server/03_pytest_pg16_s3.log`、`04_checks_pg16_s3.log`、`06_e2e_uvicorn_curl.log`。
2) PostgreSQL 16：设置 `SAI_TEST_DATABASE_URL` 后，夹具先执行 `alembic upgrade head` 并核对 `alembic_version` 已是 head（不再调 `create_all`），每个用例前清空三张业务表（`repo/tests/conftest.py`）；`repo/checks/_harness.py` 同样处理。未设置该变量时仍用 SQLite 临时库 + `create_all`，供本地开发。空库上 `alembic upgrade head` 后跑全部用例的结果见下一节。
3) 预签名密钥：`repo/app/config.py` 不含任何默认密钥；未设置 `SAI_PRESIGN_SECRET` 时 `load_settings()` 与 `create_app()` 抛 `ConfigError`；测试与检查用的密钥在进程内随机生成。

## 运行与验证

- PostgreSQL 16 + S3 兼容服务全部用例：`pytest -v -s` → 48 passed, 2 skipped（跳过的 2 条只适用于本地令牌路径，见 `repo/tests/test_presign.py` 的 `LOCAL_TOKEN_ONLY`），退出码 0；日志 `evidence-server/03_pytest_pg16_s3.log`。
- PostgreSQL 16.16 迁移：空库 → `alembic upgrade head` → `alembic current` = `0002_contract_fields (head)`，4 张表、`sai_recording_status` 枚举（六态见 `repo/app/models.py` 的 `RecordingStatus`）、`(upload_id, part_no)` 唯一索引；日志 `evidence-server/01_pg16_alembic_upgrade_head.log`。
- 13 个检查脚本（PostgreSQL 16 + S3 兼容服务）：`RESULT` 全部 PASS，其中 13 号在真实服务上实跑上传、下载与清理；日志 `evidence-server/04_checks_pg16_s3.log`。
- PostgreSQL 16 + 本地桩全部用例：`pytest -v -s` → 43 passed, 7 skipped，退出码 0；日志 `evidence-server/02_pytest_pg16_stub.log`。
- 真实 uvicorn + curl：分片上传（首片重发识别为重传）→ 202；存储服务回报 AES256；下载链接 `issued_by=storage`、`expires_in=600`、`X-Amz-Expires=600`；凭链接取回字节一致；篡改签名 403；无签名 403；第四人 403；清理任务退出码 0 且对象被删除；日志 `evidence-server/06_e2e_uvicorn_curl.log`。
- 各步退出码汇总：`evidence-server/05_summary.log`。
- 附：本地开发态 `repo/test.log`（SQLite + 本地桩，43 passed / 7 skipped；这 7 条需真实 S3 服务，在 PostgreSQL 16 + S3 实跑中全部 PASSED）。

## 已知限制

1. 实跑用的 S3 兼容服务是 pgsty/silo（MinIO 服务端的社区分支），不是上游 MinIO：本次实测 `dl.min.io` 返回 410（页面写明开源服务端已归档、不再提供下载），本机到 Docker Hub 连接超时、quay 拒绝匿名拉取（见 `evidence-server/07_s3_service.log`）。客户自有云账号下的真实桶上没有实跑，接入时按同一套用例与检查脚本复验。
2. 本地验证用的 KMS 主密钥是静态密钥；生产应接客户 KMS（`SAI_STORAGE_SSE=aws:kms` + `SAI_STORAGE_SSE_KMS_KEY_ID`）。
3. S2-IAM 仍是接口桩。
4. 分片以每片一个对象 + `_uploads/{upload_id}/meta.json` 存放，合并后整文件由 boto3 托管传输上传（超阈值自动 multipart）；S3 客户端用 path-style 寻址（`repo/app/storage.py:180` 的 `_make_s3_client`），客户桶若只接受 virtual-host 风格需改这一处。
5. 本地桩 `LocalPrivateBucket` 只写 SSE 标记、不做真实加密；未配置 `SAI_STORAGE_ENDPOINT` 时应用打 WARNING 并退回本地桩，仅可用于测试与本地开发。
6. `create_app()` 与清理任务入口自建引擎时会调用 `create_all`；本次全部 PostgreSQL 16 实跑（pytest、检查脚本 09/10/13、uvicorn 端到端）都在 `alembic upgrade head` 之后的库上执行，此时该调用为空操作，表结构由迁移建立。
7. 清理任务的定时调度未接系统 cron（属 S2-INFRA）。
8. 截图是本地渲染的输出图（`repo/tools/render_text_png.ps1`），内容以 `repo/evidence/*.txt` 原文为准。

## 回滚方式

- 数据库：`alembic downgrade 0001_sai_recording` 再 `alembic downgrade base`（`0002` 的 downgrade 逐表 drop；PostgreSQL 不支持删除枚举值，`failed` 会保留）。
- 任务：停掉调用 `python -m app.tasks.cleanup` 的调度条目即可，无常驻进程。
- 对象存储：删除桶内 `org_id/site_id/visit_id/uuid` 对象与 `_uploads/` 前缀的分片临时对象可清场；清空 `SAI_STORAGE_ENDPOINT` 与两个密钥只会退回本地桩，仅限开发环境（见已知限制 5）。
- 代码：`git revert` 本次返工提交。
