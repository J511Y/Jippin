-- Read current permit status, including completions that predate the portfolio outbox.
-- Reconcile late files on subsequent passes, regardless of website delivery status.
WITH completed AS (
    SELECT case_id, max(status_changed_at) AS completed_at
    FROM services
    WHERE deleted_at IS NULL AND service_type = 'permit' AND status = 'done'
    GROUP BY case_id
)
SELECT c.id AS case_id, c.smb_folder_path, f.id AS file_id, f.local_path,
       f.size_bytes, f.filesystem_modified_at,
       -- Bulk scheduling only. Send a presence flag, never the address itself.
       -- lookup.sql and work.matches still validate every customer match.
       (nullif(trim(c.dong), '') IS NOT NULL
        AND nullif(trim(c.ho), '') IS NOT NULL
        AND coalesce(
            nullif(trim(c.road_address_normalized->>'road_addr_part1'), ''),
            nullif(trim(c.road_addr), ''),
            nullif(trim(c.jibun_addr), '')
        ) IS NOT NULL) AS has_locator
FROM completed p JOIN cases c ON c.id = p.case_id
JOIN files f ON f.case_id = c.id
WHERE c.deleted_at IS NULL AND c.status <> 'canceled'
  AND c.smb_folder_path IS NOT NULL
  AND f.storage_scope = 'case_folder'
  AND f.deleted_at IS NULL AND f.missing_at IS NULL
  AND f.size_bytes BETWEEN 1 AND 33554432
  AND f.pixel_width IS DISTINCT FROM 0 AND f.pixel_height IS DISTINCT FROM 0
  AND lower(normalize(regexp_replace(f.local_path, '^.*/', ''), NFC))
      IN ('준공도면.jpg','준공도면.jpeg','준공도면.png')
ORDER BY p.completed_at DESC NULLS LAST, f.last_seen_at DESC NULLS LAST, f.id;
