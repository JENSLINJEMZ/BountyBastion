ALTER TABLE runs DROP CONSTRAINT runs_platform_check;
ALTER TABLE runs ADD CONSTRAINT runs_platform_check
    CHECK (platform IN ('hackerone', 'bugcrowd', 'intigriti', 'lab'));
