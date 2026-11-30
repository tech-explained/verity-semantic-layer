-- Demo e-commerce warehouse. All metric definitions in pack/ reference ONLY these tables.
DROP TABLE IF EXISTS payments, order_items, orders, products, customers CASCADE;
CREATE TABLE customers (
  id INT PRIMARY KEY, first_name TEXT, last_name TEXT, email TEXT,
  segment TEXT NOT NULL,        -- consumer | small_business | enterprise
  region TEXT NOT NULL,         -- north | south | east | west | central
  created_at TIMESTAMP NOT NULL
);
CREATE TABLE products (
  id INT PRIMARY KEY, name TEXT NOT NULL,
  category TEXT NOT NULL,       -- furniture | electronics | apparel | grocery
  unit_cost NUMERIC(10,2) NOT NULL
);
CREATE TABLE orders (
  id INT PRIMARY KEY, customer_id INT NOT NULL REFERENCES customers(id),
  status TEXT NOT NULL,         -- completed | cancelled | pending
  ordered_at TIMESTAMP NOT NULL
);
CREATE TABLE order_items (
  id INT PRIMARY KEY, order_id INT NOT NULL REFERENCES orders(id),
  product_id INT NOT NULL REFERENCES products(id),
  quantity INT NOT NULL, unit_price NUMERIC(10,2) NOT NULL
);
CREATE TABLE payments (
  id INT PRIMARY KEY, order_id INT NOT NULL REFERENCES orders(id),
  amount NUMERIC(10,2) NOT NULL,
  status TEXT NOT NULL,         -- succeeded | failed
  refunded BOOLEAN NOT NULL DEFAULT FALSE,
  paid_at TIMESTAMP NOT NULL
);
CREATE INDEX ON payments(paid_at);
CREATE INDEX ON orders(customer_id);
CREATE INDEX ON order_items(order_id);
