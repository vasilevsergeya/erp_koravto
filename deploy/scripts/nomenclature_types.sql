CREATE TABLE nomenclature_types (
    code TEXT PRIMARY KEY NOT NULL CHECK (length(trim(code)) > 0)
) WITHOUT ROWID;

INSERT INTO nomenclature_types(code) VALUES ('MOBS');

ALTER TABLE articles ADD COLUMN nomenclature_type TEXT NOT NULL DEFAULT 'MOBS'
    REFERENCES nomenclature_types(code);

CREATE INDEX articles_by_nomenclature_type ON articles(nomenclature_type);
