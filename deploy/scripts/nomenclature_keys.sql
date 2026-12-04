BEGIN IMMEDIATE;
ALTER TABLE article_models RENAME TO old_article_models;
ALTER TABLE articles RENAME TO old_articles;
DROP INDEX articles_by_nomenclature_type;
CREATE TABLE articles (
    part_number TEXT NOT NULL COLLATE NOCASE,
    english_name TEXT, korean_name TEXT, price_krw INTEGER, sale_price_usd REAL,
    hs_code TEXT, net_weight_kg REAL, length_cm REAL, width_cm REAL, height_cm REAL,
    model_count INTEGER NOT NULL DEFAULT 0, newest_year INTEGER,
    nomenclature_type TEXT NOT NULL DEFAULT 'MOBS' REFERENCES nomenclature_types(code),
    cube_volume_cm3 REAL CHECK (cube_volume_cm3 >= 0),
    PRIMARY KEY (part_number, nomenclature_type)
) WITHOUT ROWID;
CREATE INDEX articles_by_nomenclature_type ON articles(nomenclature_type);
CREATE TABLE article_models (
    part_number TEXT NOT NULL COLLATE NOCASE,
    model_id INTEGER NOT NULL REFERENCES models(id),
    nomenclature_type TEXT NOT NULL DEFAULT 'MOBS',
    PRIMARY KEY (part_number, nomenclature_type, model_id),
    FOREIGN KEY (part_number, nomenclature_type) REFERENCES articles(part_number, nomenclature_type)
) WITHOUT ROWID;
INSERT INTO articles (
    part_number, english_name, korean_name, price_krw, sale_price_usd, hs_code, net_weight_kg,
    length_cm, width_cm, height_cm, model_count, newest_year, nomenclature_type
)
SELECT part_number, english_name, korean_name, price_krw, sale_price_usd, hs_code, net_weight_kg,
       length_cm, width_cm, height_cm, model_count, newest_year, nomenclature_type FROM old_articles;
INSERT INTO article_models (part_number, model_id, nomenclature_type)
SELECT am.part_number, am.model_id, a.nomenclature_type
FROM old_article_models am JOIN old_articles a ON a.part_number = am.part_number;
DROP TABLE old_article_models;
DROP TABLE old_articles;
COMMIT;
