CREATE TABLE IF NOT EXISTS owners (
    id INTEGER PRIMARY KEY NOT NULL,
    max_user_id INTEGER NOT NULL UNIQUE,
    name TEXT NOT NULL CHECK(length(trim(name)) > 0),
    subscription_until DATETIME NOT NULL DEFAULT (datetime('now', '+14 days'))
);

CREATE TABLE IF NOT EXISTS services (
    id INTEGER PRIMARY KEY NOT NULL,
    owner_id INTEGER NOT NULL REFERENCES owners(id),
    name TEXT NOT NULL CHECK(length(trim(name)) > 0),
    price_kopecks INTEGER NOT NULL CHECK(typeof(price_kopecks)='integer' AND price_kopecks >= 0),
    duration_minutes INTEGER NOT NULL CHECK(typeof(duration_minutes)='integer' AND duration_minutes > 0),
    is_active BOOLEAN NOT NULL DEFAULT 1 CHECK(is_active IN (0,1)),
    UNIQUE(owner_id, id)
);

CREATE TABLE IF NOT EXISTS slots (
    id INTEGER PRIMARY KEY NOT NULL,
    owner_id INTEGER NOT NULL REFERENCES owners(id),
    date DATE NOT NULL,
    time TIME NOT NULL,
    UNIQUE(owner_id, date, time),
    UNIQUE(owner_id, id)
);

CREATE TABLE IF NOT EXISTS bookings (
    id INTEGER PRIMARY KEY NOT NULL,
    owner_id INTEGER NOT NULL,
    slot_id INTEGER NOT NULL UNIQUE,
    service_id INTEGER NOT NULL,
    client_max_user_id INTEGER NOT NULL,
    client_name TEXT NOT NULL CHECK(length(trim(client_name)) > 0),
    client_phone TEXT NOT NULL CHECK(length(trim(client_phone)) > 0),
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(owner_id, slot_id) REFERENCES slots(owner_id, id),
    FOREIGN KEY(owner_id, service_id) REFERENCES services(owner_id, id)
);

CREATE INDEX IF NOT EXISTS bookings_client ON bookings(client_max_user_id);
CREATE INDEX IF NOT EXISTS bookings_owner ON bookings(owner_id);
