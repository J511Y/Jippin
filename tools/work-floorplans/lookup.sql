-- A search is for one address, one building and one line. Reject other
-- buildings before the LIMIT, even in complexes with many more than 257 units.
-- A null parameter can only be sent after an explicit "동 구분 없음" choice.
-- Any other building recorded at this road address, on any line, blocks it.
WITH address_hits AS MATERIALIZED (
    SELECT c.id, c.smb_folder_path, c.dong, c.ho, c.road_addr,
           c.road_address_normalized->>'road_addr_part1' AS road1, c.jibun_addr,
           (%(dong)s::text IS NULL AND trim(coalesce(c.dong, '')) <> '') AS block_conflict,
           regexp_replace(trim(c.ho), '\s*호$', '') AS unit_no
    FROM cases c
    WHERE c.deleted_at IS NULL AND c.status <> 'canceled'
      AND (
        trim(split_part(c.road_addr, '(', 1)) = ANY(%(roads)s::text[])
        OR trim(c.road_address_normalized->>'road_addr_part1') = ANY(%(roads)s::text[])
        OR (cardinality(%(lots)s::text[]) > 0 AND EXISTS (
            SELECT 1 FROM unnest(%(lots)s::text[]) AS lots(lot)
            WHERE starts_with(
                trim(normalize(split_part(c.jibun_addr, '(', 1), NFC)) || ' ', lot || ' '
            )
        ))
      )
      AND (%(dong)s::text IS NULL OR ltrim(upper(regexp_replace(regexp_replace(
              regexp_replace(normalize(c.dong,NFC),'\s+','','g'),'^제(?=[0-9])',''),
              '동$','')), '0') = %(dong)s)
), scoped AS (
    SELECT h.* FROM address_hits h
    WHERE NOT EXISTS (SELECT 1 FROM address_hits WHERE block_conflict)
      AND EXISTS (SELECT 1 FROM services s WHERE s.case_id = h.id
                  AND s.service_type = 'permit' AND s.status = 'done' AND s.deleted_at IS NULL)
    UNION ALL
    (SELECT * FROM address_hits WHERE block_conflict LIMIT 1)
)
SELECT c.id AS case_id, c.road_addr, c.road1, c.jibun_addr, c.smb_folder_path,
       c.dong, c.ho, c.block_conflict, f.id AS file_id, f.local_path, f.size_bytes,
       f.filesystem_modified_at, f.usable,
       -- A known sheet in another format is held, never sent to the reader.
       -- A correlated scalar probe keeps the case_id index. PostgreSQL can
       -- otherwise hash the entire files table for EXISTS in this projection.
       NOT c.block_conflict AND f.id IS NULL AND coalesce((
           SELECT true FROM files ot WHERE ot.case_id = c.id
             AND ot.storage_scope = 'case_folder' AND ot.deleted_at IS NULL
             AND ot.missing_at IS NULL
             AND lower(normalize(regexp_replace(ot.local_path,'^.*/',''), NFC))
                 ~ '^준공도면[[:space:]]*[.](jpg|jpeg|png|pdf|dwg|dxf|tiff?|bmp|webp|heic|heif|hwp|hwpx|gif)$'
           LIMIT 1
       ), false) AS held_format,
       f.id IS NOT NULL OR (NOT c.block_conflict AND coalesce((
           SELECT true FROM files ix WHERE ix.case_id = c.id
             AND ix.storage_scope = 'case_folder' AND ix.deleted_at IS NULL
             AND ix.missing_at IS NULL LIMIT 1), false)) AS indexed
FROM scoped c
LEFT JOIN LATERAL (
    SELECT id, local_path, size_bytes, last_seen_at, filesystem_modified_at,
           size_bytes BETWEEN 1 AND 33554432
           AND pixel_width IS DISTINCT FROM 0 AND pixel_height IS DISTINCT FROM 0 AS usable
    FROM files
    WHERE NOT c.block_conflict AND case_id = c.id AND storage_scope='case_folder'
      AND deleted_at IS NULL AND missing_at IS NULL
      AND lower(normalize(regexp_replace(local_path,'^.*/',''), NFC))
          IN ('준공도면.jpg','준공도면.jpeg','준공도면.png')
) f ON true
WHERE c.block_conflict OR (c.unit_no ~ '^[0-9]{3,5}$' AND length(ltrim(c.unit_no,'0')) >= 3
  AND right(c.unit_no,2) = %(line)s)
ORDER BY (f.usable IS TRUE) DESC, (ltrim(c.unit_no,'0') = %(ho)s) DESC NULLS LAST,
         f.last_seen_at DESC NULLS LAST, c.id, f.id
LIMIT 257;
