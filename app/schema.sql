CREATE TABLE IF NOT EXISTS users (
  id BIGSERIAL PRIMARY KEY,
  role TEXT NOT NULL CHECK (role IN ('customer','restaurant','rider','admin')),
  password_hash TEXT,
  capacity INT CHECK (capacity > 0),
  lat DOUBLE PRECISION, lng DOUBLE PRECISION
);
CREATE TABLE IF NOT EXISTS orders (
  id BIGSERIAL PRIMARY KEY,
  customer_id BIGINT NOT NULL REFERENCES users(id),
  restaurant_id BIGINT NOT NULL REFERENCES users(id),
  rider_id BIGINT REFERENCES users(id),
  status TEXT NOT NULL DEFAULT 'PLACED'
    CHECK (status IN ('PLACED','ACCEPTED','READY','PICKED_UP','DELIVERED','CANCELLED')),
  total NUMERIC(10,2) NOT NULL,
  lat DOUBLE PRECISION, lng DOUBLE PRECISION,
  paid_at TIMESTAMPTZ, ready_at TIMESTAMPTZ,
  version INT NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS orders_status ON orders(status);
CREATE INDEX IF NOT EXISTS orders_rider ON orders(rider_id);
CREATE TABLE IF NOT EXISTS order_events (
  id BIGSERIAL PRIMARY KEY,
  order_id BIGINT NOT NULL REFERENCES orders(id),
  from_status TEXT, to_status TEXT NOT NULL,
  actor TEXT NOT NULL, reason TEXT,
  at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS offers (
  id BIGSERIAL PRIMARY KEY,
  order_id BIGINT NOT NULL REFERENCES orders(id),
  rider_id BIGINT NOT NULL REFERENCES users(id),
  status TEXT NOT NULL DEFAULT 'pending'
    CHECK (status IN ('pending','accepted','expired','void')),
  expires_at TIMESTAMPTZ NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS one_pending_offer ON offers(order_id) WHERE status = 'pending';
CREATE TABLE IF NOT EXISTS idempotency_keys (
  user_id BIGINT NOT NULL, key TEXT NOT NULL,
  request_hash TEXT NOT NULL, response JSONB,
  UNIQUE (user_id, key)
);
CREATE TABLE IF NOT EXISTS payment_events (
  event_id TEXT UNIQUE NOT NULL,
  order_id BIGINT NOT NULL REFERENCES orders(id),
  amount NUMERIC(10,2) NOT NULL,
  received_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
