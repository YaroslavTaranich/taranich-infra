-- Return only counts. Each accepted form must match its own seed and snapshot.
WITH verified AS (
  SELECT r.form_variant, b.code
  FROM website_estimate_requests r
  JOIN bundle_templates b ON b.id::text = r.payload->>'bundleId' AND b.active
  WHERE r.status = 'new' AND r.bundle_status = 'captured'
    AND EXISTS (SELECT FROM website_lead_events e
                WHERE e.lead_id = r.id AND e.event_type = 'lead_received'
                  AND e.sent_at IS NULL AND e.attempts = 0)
    AND r.payload->>'formVariant' = r.form_variant
    AND r.id::text = r.payload->>'requestId'
    AND r.bundle_snapshot->>'id' = b.id::text
    AND r.bundle_snapshot->>'code' = b.code
    AND r.bundle_snapshot->>'version' = b.version::text
    AND jsonb_array_length(r.bundle_snapshot->'items') > 0
    AND (SELECT jsonb_agg(item->'roleCode' ORDER BY item->>'roleCode')
         FROM jsonb_array_elements(r.bundle_snapshot->'items') item)
      = (SELECT jsonb_agg(role_code ORDER BY role_code)
         FROM bundle_template_items WHERE bundle_template_id = b.id)
)
SELECT (SELECT count(*) FROM website_estimate_requests),
       count(*) FILTER (WHERE form_variant = 'short' AND code = 'wedding_50_150_dj_basic'),
       count(*) FILTER (WHERE form_variant = 'extended' AND code = 'backline_basic'),
       (SELECT count(*) FROM estimates),
       (SELECT count(*) FROM website_lead_events)
FROM verified;
