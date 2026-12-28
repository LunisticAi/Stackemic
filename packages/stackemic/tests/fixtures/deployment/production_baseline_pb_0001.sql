PRAGMA foreign_keys=OFF;
BEGIN TRANSACTION;
CREATE TABLE items ( id INTEGER NOT NULL, name VARCHAR(120) NOT NULL, PRIMARY KEY (id) );
INSERT INTO items VALUES(1,'retained-release-item');
CREATE TABLE "alembic_version" (version_num VARCHAR(32) NOT NULL, CONSTRAINT "alembic_version_pkc" PRIMARY KEY (version_num));
INSERT INTO alembic_version VALUES('pb_0001');
COMMIT;
