-- The completion outbox belongs to the portfolio site. Never claim or acknowledge it.
-- Normalize each path once. A parent immediately precedes its first descendant
-- when components are ordered lexicographically. "101" and "1010" are siblings.
WITH folders AS MATERIALIZED (
    SELECT id, parts, lead(parts) OVER (ORDER BY parts, id) AS following
    FROM (
        SELECT id, array_remove(string_to_array(
            lower(normalize(replace(trim(smb_folder_path), chr(92), '/'), NFC)), '/'
        ), '') COLLATE "C" AS parts
        FROM cases
        WHERE deleted_at IS NULL AND smb_folder_path IS NOT NULL AND trim(smb_folder_path)<>''
    ) paths
), recent AS MATERIALIZED (
    SELECT d.case_event_id AS event, c.id AS case_id, c.job_no,
           c.smb_folder_path AS folder, f.parts
    FROM portfolio_automation_deliveries d
    JOIN cases c ON c.id = d.case_id
    JOIN services s ON s.id = d.service_id AND s.case_id = c.id
    JOIN folders f ON f.id = c.id
    WHERE d.case_event_id > {baseline}
      AND c.deleted_at IS NULL AND c.status <> 'canceled'
      AND s.deleted_at IS NULL AND s.status = 'done' AND s.service_type = 'permit'
      AND cardinality(f.parts) > 0
      AND NOT (f.parts && ARRAY['.', '..'])
      AND f.parts IS DISTINCT FROM f.following[1:cardinality(f.parts)]
), prefixes AS (
    -- Include the full path to exclude the last case in an identical-path group.
    SELECT r.case_id, r.parts[1:depth] AS path
    FROM recent r CROSS JOIN LATERAL generate_series(1, cardinality(r.parts)) AS depth
), conflicts AS (
    SELECT DISTINCT p.case_id FROM prefixes p
    JOIN folders other ON other.parts = p.path AND other.id <> p.case_id
)
SELECT event, case_id, job_no, folder
FROM recent r
WHERE NOT EXISTS (SELECT 1 FROM conflicts c WHERE c.case_id = r.case_id)
ORDER BY event DESC;
