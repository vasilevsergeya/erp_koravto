"""Store 1C fitments as references to the ERP model directory."""


def install_model_links(db):
    db.execute("""CREATE TABLE IF NOT EXISTS onec_model_aliases (
        source_name TEXT NOT NULL COLLATE NOCASE,
        source_year INTEGER NOT NULL,
        model_id INTEGER NOT NULL REFERENCES models(id),
        PRIMARY KEY(source_name, source_year)
    ) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS onec_article_model_matches (
        part_number TEXT NOT NULL COLLATE NOCASE, nomenclature_type TEXT NOT NULL,
        source_name TEXT NOT NULL COLLATE NOCASE, source_year INTEGER NOT NULL,
        model_id INTEGER NOT NULL REFERENCES models(id),
        PRIMARY KEY(part_number,nomenclature_type,source_name,source_year,model_id),
        FOREIGN KEY(part_number,nomenclature_type) REFERENCES articles ON DELETE CASCADE
    ) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS article_onec_model_labels (
        part_number TEXT NOT NULL COLLATE NOCASE, nomenclature_type TEXT NOT NULL,
        vehicle_name TEXT NOT NULL, source_year INTEGER NOT NULL,
        PRIMARY KEY(part_number,nomenclature_type,vehicle_name,source_year),
        FOREIGN KEY(part_number,nomenclature_type) REFERENCES articles ON DELETE CASCADE
    ) WITHOUT ROWID""")
    db.execute("CREATE INDEX IF NOT EXISTS article_models_by_model ON article_models(model_id)")
    db.execute("""CREATE TRIGGER IF NOT EXISTS model_year_to_articles
        AFTER UPDATE OF year ON models WHEN OLD.year IS NOT NEW.year
        BEGIN
            UPDATE articles SET newest_year = (
                SELECT MAX(m.year) FROM article_models a JOIN models m ON m.id=a.model_id
                WHERE a.part_number=articles.part_number AND a.nomenclature_type=articles.nomenclature_type
            )
            WHERE (part_number,nomenclature_type) IN (
                SELECT part_number,nomenclature_type FROM article_models WHERE model_id=NEW.id
            );
        END""")


def install_legacy_input(db):
    """Route old imports of known source names through the same relation."""
    db.execute("DROP TRIGGER IF EXISTS main.link_imported_model_label")
    db.execute("""CREATE TRIGGER main.link_imported_model_label
        AFTER INSERT ON article_onec_model_labels
        WHEN EXISTS (SELECT 1 FROM onec_article_model_matches x
            WHERE (x.part_number,x.nomenclature_type,x.source_name,x.source_year)=
                  (NEW.part_number,NEW.nomenclature_type,NEW.vehicle_name,NEW.source_year))
        OR EXISTS (SELECT 1 FROM onec_model_aliases
                   WHERE source_name=NEW.vehicle_name AND source_year=NEW.source_year)
        BEGIN
            INSERT INTO article_models(part_number,nomenclature_type,model_id)
                SELECT NEW.part_number,NEW.nomenclature_type,x.model_id FROM onec_article_model_matches x
                WHERE (x.part_number,x.nomenclature_type,x.source_name,x.source_year)=
                      (NEW.part_number,NEW.nomenclature_type,NEW.vehicle_name,NEW.source_year)
                UNION ALL
                SELECT NEW.part_number,NEW.nomenclature_type,model_id FROM onec_model_aliases
                WHERE source_name=NEW.vehicle_name AND source_year=NEW.source_year
                  AND NOT EXISTS (SELECT 1 FROM onec_article_model_matches x
                      WHERE (x.part_number,x.nomenclature_type,x.source_name,x.source_year)=
                            (NEW.part_number,NEW.nomenclature_type,NEW.vehicle_name,NEW.source_year))
                ON CONFLICT DO NOTHING;
            UPDATE articles SET (model_count,newest_year) = (
                SELECT COUNT(*),MAX(m.year) FROM article_models a JOIN models m ON m.id=a.model_id
                WHERE a.part_number=NEW.part_number AND a.nomenclature_type=NEW.nomenclature_type
            ) WHERE part_number=NEW.part_number AND nomenclature_type=NEW.nomenclature_type;
            DELETE FROM article_onec_model_labels WHERE part_number=NEW.part_number
                AND nomenclature_type=NEW.nomenclature_type AND vehicle_name=NEW.vehicle_name
                AND source_year=NEW.source_year;
        END""")


def resolve_model(db, name, year, brand, code=None):
    """Reuse the original source identity even after a directory model is renamed."""
    name = name.strip()
    year = int(year or 0)
    if not name or not brand:
        raise ValueError("A model name and a verified make are required")
    mapped = db.execute("SELECT model_id FROM onec_model_aliases WHERE source_name=? AND source_year=?",
                        (name, year)).fetchone()
    if mapped:
        return mapped[0]
    if code:
        row = db.execute("SELECT id FROM models WHERE brand=? AND model_code=?", (brand, code)).fetchone()
        if not row:
            raise ValueError(f"Unknown directory model {brand} {code}")
    else:
        matches = db.execute("""SELECT id FROM models WHERE brand=? AND name_en=? COLLATE NOCASE
                                AND (year=? OR ?=0)""", (brand, name, year, year)).fetchall()
        if len(matches) > 1:
            raise ValueError(f"Choose a directory code for {name}")
        row = matches[0] if matches else None
    if not row:
        return None
    model_id = row[0]
    db.execute("INSERT INTO onec_model_aliases(source_name,source_year,model_id) VALUES (?,?,?)",
               (name, year, model_id))
    return model_id


def link_onec_model(db, number, kind, name, year, brand, code=None):
    """Call inside the catalog import transaction."""
    name, year = name.strip(), int(year or 0)
    key = (number, kind, name, year)
    matches = db.execute("""SELECT model_id FROM onec_article_model_matches
        WHERE (part_number,nomenclature_type,source_name,source_year)=(?,?,?,?)
        ORDER BY model_id""", key).fetchall()
    if not matches:
        model_id = resolve_model(db, name, year, brand, code)
        if model_id is None:
            db.execute("INSERT INTO article_onec_model_labels VALUES (?,?,?,?) ON CONFLICT DO NOTHING", key)
            return None
        matches = [(model_id,)]
    db.executemany("""INSERT INTO article_models(part_number,nomenclature_type,model_id)
                      VALUES (?,?,?) ON CONFLICT DO NOTHING""",
                   [(number, kind, model_id) for model_id, in matches])
    db.execute("""DELETE FROM article_onec_model_labels
        WHERE (part_number,nomenclature_type,vehicle_name,source_year)=(?,?,?,?)""", key)
    db.execute("""UPDATE articles SET (model_count,newest_year) = (
        SELECT COUNT(*),MAX(m.year) FROM article_models a JOIN models m ON m.id=a.model_id
        WHERE a.part_number=? AND a.nomenclature_type=?
    ) WHERE part_number=? AND nomenclature_type=?""", (number, kind, number, kind))
    return matches[0][0] if len(matches) == 1 else tuple(row[0] for row in matches)


def preserve_onec_models(db):
    """Rebuild using the directory's current values and remap IDs in the new file."""
    if not db.execute("PRAGMA previous.table_info(onec_model_aliases)").fetchone():
        return
    install_model_links(db)
    db.execute("""INSERT INTO models(brand,model_code,name_en,name_ko,year)
        SELECT p.brand,p.model_code,p.name_en,p.name_ko,p.year FROM previous.models p
        WHERE p.id IN (SELECT model_id FROM previous.onec_model_aliases
                       UNION SELECT model_id FROM previous.article_models WHERE nomenclature_type<>'MOBS')
        ON CONFLICT(brand,model_code) DO UPDATE SET
          name_en=excluded.name_en,name_ko=excluded.name_ko,year=excluded.year""")
    db.execute("""INSERT INTO onec_model_aliases(source_name,source_year,model_id)
        SELECT a.source_name,a.source_year,m.id FROM previous.onec_model_aliases a
        JOIN previous.models p ON p.id=a.model_id
        JOIN models m ON (m.brand,m.model_code)=(p.brand,p.model_code)""")


def preserve_article_matches(db):
    """Restore source-specific decisions after articles and directory IDs have been rebuilt."""
    if not db.execute("PRAGMA previous.table_info(onec_model_aliases)").fetchone():
        return
    if db.execute("PRAGMA previous.table_info(onec_article_model_matches)").fetchone():
        db.execute("""INSERT INTO onec_article_model_matches
            SELECT x.part_number,x.nomenclature_type,x.source_name,x.source_year,m.id
            FROM previous.onec_article_model_matches x
            JOIN articles a USING(part_number,nomenclature_type)
            JOIN previous.models p ON p.id=x.model_id
            JOIN models m ON (m.brand,m.model_code)=(p.brand,p.model_code)""")
    install_legacy_input(db)
    if db.execute("PRAGMA previous.table_info(article_onec_model_labels)").fetchone():
        db.execute("""INSERT INTO article_onec_model_labels
            SELECT x.part_number,x.nomenclature_type,x.vehicle_name,x.source_year
            FROM previous.article_onec_model_labels x JOIN articles a USING(part_number,nomenclature_type)""")
