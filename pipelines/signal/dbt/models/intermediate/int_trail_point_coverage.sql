-- A point counts as covered for a carrier when any of that carrier's technologies lists its cell.
-- Its release is the oldest of those files, because the claim is only as current as that file.
-- Release codes are a month letter (J June, D December) and a two-digit year, such as J26 or
-- D25_31dec2025, so they are ordered by year, then month, not as text.
select
    trail_point_id,
    carrier,
    any_value(h3_cell_res9) as h3_cell_res9,
    bool_or(covered) as covered,
    arg_min(
        fcc_release,
        substr(fcc_release, 2, 2) || case left(fcc_release, 1) when 'J' then '06' else '12' end
    ) as fcc_release
from {{ ref('stg_fcc_coverage') }}
group by trail_point_id, carrier
