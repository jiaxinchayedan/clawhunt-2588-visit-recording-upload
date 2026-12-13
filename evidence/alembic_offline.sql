BEGIN;

CREATE TABLE alembic_version (
    version_num VARCHAR(32) NOT NULL, 
    CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num)
);

-- Running upgrade  -> 0001_sai_recording

CREATE TYPE sai_recording_status AS ENUM ('uploading', 'uploaded', 'transcribing', 'transcribed', 'deleted');

CREATE TABLE sai_recording (
    id UUID NOT NULL, 
    org_id VARCHAR(64) NOT NULL, 
    site_id VARCHAR(64) NOT NULL, 
    visit_id VARCHAR(64) NOT NULL, 
    object_key VARCHAR(255) NOT NULL, 
    duration_sec INTEGER DEFAULT '0' NOT NULL, 
    size_bytes BIGINT DEFAULT '0' NOT NULL, 
    format VARCHAR(8) NOT NULL, 
    sha256 VARCHAR(64), 
    status sai_recording_status DEFAULT 'uploading' NOT NULL, 
    retention_until TIMESTAMP WITH TIME ZONE, 
    created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    created_by VARCHAR(64) NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    deleted_at TIMESTAMP WITH TIME ZONE, 
    PRIMARY KEY (id)
);

CREATE INDEX ix_sai_recording_org_site_visit ON sai_recording (org_id, site_id, visit_id);

CREATE INDEX ix_sai_recording_status_retention ON sai_recording (status, retention_until);

ALTER TABLE sai_recording ADD CONSTRAINT uq_sai_recording_object_key UNIQUE (object_key);

INSERT INTO alembic_version (version_num) VALUES ('0001_sai_recording') RETURNING alembic_version.version_num;

-- Running upgrade 0001_sai_recording -> 0002_contract_fields

ALTER TYPE sai_recording_status ADD VALUE IF NOT EXISTS 'failed';

ALTER TABLE sai_recording ADD COLUMN uploader_id VARCHAR(64);

ALTER TABLE sai_recording ADD COLUMN supervisor_id VARCHAR(64);

UPDATE sai_recording SET uploader_id = created_by WHERE uploader_id IS NULL;

ALTER TABLE sai_recording ALTER COLUMN uploader_id SET NOT NULL;

CREATE INDEX ix_sai_recording_uploader ON sai_recording (uploader_id);

CREATE TABLE sai_recording_part (
    id UUID NOT NULL, 
    org_id VARCHAR(64) NOT NULL, 
    site_id VARCHAR(64) NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    created_by VARCHAR(64) NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    deleted_at TIMESTAMP WITH TIME ZONE, 
    upload_id VARCHAR(64) NOT NULL, 
    part_no INTEGER NOT NULL, 
    recording_id UUID NOT NULL, 
    object_key VARCHAR(255) NOT NULL, 
    size_bytes BIGINT NOT NULL, 
    sha256 VARCHAR(64) NOT NULL, 
    PRIMARY KEY (id), 
    CONSTRAINT uq_sai_recording_part_upload_part UNIQUE (upload_id, part_no)
);

CREATE INDEX ix_sai_recording_part_recording ON sai_recording_part (recording_id);

CREATE TABLE cleanup_log (
    id UUID NOT NULL, 
    org_id VARCHAR(64) NOT NULL, 
    site_id VARCHAR(64) NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    created_by VARCHAR(64) NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    deleted_at TIMESTAMP WITH TIME ZONE, 
    recording_id UUID NOT NULL, 
    object_key VARCHAR(255) NOT NULL, 
    result VARCHAR(16) NOT NULL, 
    error TEXT, 
    PRIMARY KEY (id)
);

CREATE INDEX ix_cleanup_log_recording ON cleanup_log (recording_id);

CREATE INDEX ix_cleanup_log_result ON cleanup_log (result);

UPDATE alembic_version SET version_num='0002_contract_fields' WHERE alembic_version.version_num = '0001_sai_recording';

COMMIT;

