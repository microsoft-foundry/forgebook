# Forgebook monthly traffic history

`traffic-history.ts` queries the last 90 days of production Forgebook page views, then stores monthly aggregate counts in `analytics/traffic-history.json`. The scheduled workflow runs on the first of each month and opens or updates a pull request, so rollups are reviewed before entering the repository.

The rollup records monthly views and session counts by referring source, page path, and one of four classifications:

- `human`: browser page views without a recognized crawler or synthetic signal
- `ai-referral`: a browser visit referred by a recognized AI assistant
- `crawler`: a recognized crawler or headless browser that ran the page telemetry
- `synthetic`: an App Insights synthetic-source tag

The data intentionally omits raw referrer URLs, search queries, IP addresses, and user-agent strings. It only records traffic that ran the browser telemetry; direct agent requests for `.md`, `llms.txt`, and other files are not visible on GitHub Pages and are not represented.

The monthly workflow reuses the Azure OIDC credentials and `APP_INSIGHTS_RESOURCE_ID` already used by `deploy.yml`. It also needs the repository's `GITHUB_TOKEN` to open a pull request, with Actions allowed to create pull requests in repository settings.

Google Search Console queries, impressions, clicks, and position require a verified URL-prefix property and a read-only API identity. Bing query data requires a verified site and Webmaster API key. Those integrations are not included in this App Insights rollup because neither property access nor credentials are available to the workflow yet.
