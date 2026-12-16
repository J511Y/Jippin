-- Scalar columns only, read with a role restricted to sh_erp. Empty and stale
-- indexes are not evidence that the matching apartment has no drawing.
WITH scoped AS MATERIALIZED (
    SELECT c.id, c.smb_folder_path,
           c.road_addr, c.road_address_normalized->>'road_addr_part1' AS road1,
           c.jibun_addr,
           nullif(regexp_replace(trim(c.dong), '동$', ''), '') = %(dong)s AS same_dong,
           nullif(regexp_replace(trim(c.ho), '호$', ''), '') = %(ho)s AS same_ho
    FROM cases c
    WHERE c.deleted_at IS NULL AND c.status <> 'canceled'
      AND EXISTS (SELECT 1 FROM services s WHERE s.case_id = c.id
                  AND s.service_type = 'permit' AND s.status = 'done' AND s.deleted_at IS NULL)
      AND (
        trim(split_part(c.road_addr, '(', 1)) = ANY(%(roads)s::text[])
        OR trim(c.road_address_normalized->>'road_addr_part1') = ANY(%(roads)s::text[])
        OR trim(split_part(c.jibun_addr, '(', 1)) = ANY(%(lots)s::text[])
        OR (trim(c.sido) = ANY(%(provinces)s::text[]) AND trim(c.sigungu) = %(district)s
            AND normalize(trim(c.building_name), NFC) = %(apartment)s)
    )
)
SELECT c.id AS case_id, c.road_addr, c.road1, c.jibun_addr, c.smb_folder_path,
       f.id AS file_id, f.local_path, f.size_bytes
FROM scoped c
LEFT JOIN LATERAL (
    SELECT id, local_path, size_bytes, last_seen_at
    FROM files
    WHERE case_id = c.id AND storage_scope='case_folder'
      AND deleted_at IS NULL AND missing_at IS NULL
      AND size_bytes BETWEEN 1 AND 33554432
      AND pixel_width IS DISTINCT FROM 0 AND pixel_height IS DISTINCT FROM 0
      AND lower(normalize(trim(regexp_replace(local_path,'^.*/','')), NFC))
          IN ('준공도면.jpg','변경전-모형.jpg')
) f ON true
-- A large complex can span several roads. Exact address rows must survive
-- the limit even when newer files exist for a namesake in the same district.
ORDER BY (trim(c.road1) = ANY(%(roads)s::text[])
          OR trim(split_part(c.road_addr, '(', 1)) = ANY(%(roads)s::text[])
          OR trim(split_part(c.jibun_addr, '(', 1)) = ANY(%(lots)s::text[])) IS TRUE DESC,
         (f.id IS NOT NULL) DESC, (c.same_dong AND c.same_ho) DESC NULLS LAST,
         c.same_dong DESC NULLS LAST,
         (lower(normalize(trim(regexp_replace(f.local_path,'^.*/','')), NFC))
             = '준공도면.jpg') DESC,
         f.last_seen_at DESC NULLS LAST, c.id, f.id
LIMIT 257;
