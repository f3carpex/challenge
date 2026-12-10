-- Paste into BigQuery as a SCHEDULED QUERY (runs nightly under your login).
-- Replace F3_PROJECT.F3_DATASET with the F3 project and dataset you already query.
-- Pulls 2026 onward; the scorer picks the season year from config.yaml.
SELECT
  e.id AS event_id, e.start_date, e.start_time,
  e.region_org_id, e.region_name, e.ao_org_id, e.ao_name,
  e.series_name, e.name AS event_name,
  e.location_name, e.location_latitude, e.location_longitude,
  a.user_id, a.f3_name, a.home_region_id, a.home_region_name,
  a.q_ind, a.coq_ind,
  e.pax_count, e.fng_count,
  e.bootcamp_ind, e.run_ind, e.ruck_ind, e.pre_workout_ind,
  e.first_f_ind, e.second_f_ind, e.third_f_ind,
  e.off_the_books_ind, e.convergence_ind, e.vq_ind,
  ARRAY_TO_STRING(e.all_types, ', ') AS event_types,
  ARRAY_TO_STRING(e.all_tags, ', ')  AS event_tags,
  JSON_VALUE(e.meta, '$.exclude_from_pax_vault') AS excluded_from_stats
FROM `F3_PROJECT.F3_DATASET.attendance_info` a
JOIN `F3_PROJECT.F3_DATASET.event_info` e
  ON a.event_instance_id = e.id
WHERE (LOWER(e.region_name) = 'carpex' OR LOWER(a.home_region_name) = 'carpex')
  AND e.start_date >= '2026-01-01'
