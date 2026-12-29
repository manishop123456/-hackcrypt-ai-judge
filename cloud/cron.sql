-- Five-minute synchronisation. Run once in the Supabase SQL editor AFTER the
-- website is deployed. Replace the two <...> values. Do not save this file with them.

CREATE EXTENSION IF NOT EXISTS pg_cron;
CREATE EXTENSION IF NOT EXISTS pg_net;

SELECT vault.create_secret('https://<your-site>.vercel.app/hackcrypt/evaluation/api/cron/sync', 'hackcrypt_sync_url');
SELECT vault.create_secret('<CRON_SECRET>', 'hackcrypt_sync_secret');

SELECT cron.schedule('hackcrypt-sync', '*/5 * * * *', $$
  SELECT net.http_post(
    url := (SELECT decrypted_secret FROM vault.decrypted_secrets WHERE name = 'hackcrypt_sync_url'),
    headers := jsonb_build_object(
      'Content-Type', 'application/json',
      'Authorization', 'Bearer ' || (SELECT decrypted_secret FROM vault.decrypted_secrets WHERE name = 'hackcrypt_sync_secret')
    ),
    body := '{}'::jsonb,
    timeout_milliseconds := 60000
  );
$$);

-- Check:   SELECT status_code, created FROM net._http_response ORDER BY created DESC LIMIT 5;
-- Stop:    SELECT cron.unschedule('hackcrypt-sync');
