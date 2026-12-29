-- PostgreSQL + PostGIS production migration (not executed in the local SQLite test runtime).
-- Run after SQLAlchemy create_all on a PostgreSQL/PostGIS instance.
CREATE EXTENSION IF NOT EXISTS postgis;

-- Geography point for partner nodes (agent / wholesaler / retailer) and helper radius queries.
ALTER TABLE partner_nodes ADD COLUMN IF NOT EXISTS geom geography(Point, 4326);
UPDATE partner_nodes
   SET geom = ST_SetSRID(ST_MakePoint(longitude, latitude), 4326)::geography
 WHERE latitude IS NOT NULL AND longitude IS NOT NULL AND geom IS NULL;
CREATE INDEX IF NOT EXISTS ix_partner_nodes_geom ON partner_nodes USING GIST (geom);
CREATE INDEX IF NOT EXISTS ix_partner_nodes_province_city ON partner_nodes (province, city);

-- Example coverage query (parameterized in application code):
-- SELECT id, name, ST_Distance(geom, ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)::geography) / 1000.0 AS km
-- FROM partner_nodes
-- WHERE geom IS NOT NULL AND service_radius_km IS NOT NULL
--   AND ST_DWithin(geom, ST_SetSRID(ST_MakePoint(:lon, :lat), 4326)::geography, service_radius_km * 1000);

-- Analytics indexes for demand grouping.
CREATE INDEX IF NOT EXISTS ix_orders_province_city ON orders (province, city);
CREATE INDEX IF NOT EXISTS ix_order_items_product ON order_items (product_id);
CREATE INDEX IF NOT EXISTS ix_analytics_events_name_created ON analytics_events (event_name, created_at);
