BEGIN TRANSACTION;
CREATE TABLE audit_log (id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, event TEXT NOT NULL);
CREATE TABLE customers (id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL);
INSERT INTO "customers" VALUES(1,'Ada','ada@example.com');
INSERT INTO "customers" VALUES(2,'Grace','grace@example.com');
CREATE TABLE orders (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    total_cents INTEGER NOT NULL,
    status TEXT NOT NULL,
    refunded_cents INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
INSERT INTO "orders" VALUES(1001,1,4999,'paid',0,'2026-01-05T09:00:00+00:00');
INSERT INTO "orders" VALUES(1002,2,12000,'paid',0,'2026-01-06T14:30:00+00:00');
INSERT INTO "orders" VALUES(1003,1,2500,'paid',0,'2026-01-07T11:15:00+00:00');
CREATE TABLE refunds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    amount_cents INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
DELETE FROM "sqlite_sequence";
COMMIT;
