-- What the nightly GitHub Action reads: the copy your scheduled query keeps fresh.
-- {{TABLE_PREFIX}} = "your_project.carpex_points" (repo variable BQ_TABLE_PREFIX).
SELECT *
FROM `{{TABLE_PREFIX}}.carpex_points`
WHERE EXTRACT(YEAR FROM start_date) = @year
