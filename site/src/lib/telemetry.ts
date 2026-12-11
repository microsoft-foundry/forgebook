/**
 * Application Insights telemetry for client-side monitoring.
 *
 * Tracks page views, user sessions, unhandled errors,
 * button/link clicks, scroll depth, search queries,
 * share/copy actions, theme changes, tag filtering,
 * outbound links, and Core Web Vitals.
 *
 * The connection string is read from the PUBLIC_APP_INSIGHTS_CONNECTION_STRING
 * environment variable at build time (Astro embeds PUBLIC_* vars into the bundle).
 *
 * ## Automated traffic
 * Browsers that report automation (`navigator.webdriver`, or a HeadlessChrome
 * user agent or client-hint brand) still send telemetry, but every item carries
 * the App Insights synthetic-source tag, e.g. "Automation: webdriver". Keep
 * reader-facing queries to real visitors with:
 *   | where isempty(operation_SyntheticSource)
 * Automation that hides both signals is not detected.
 *
 * ## Usage from Astro module scripts
 *   import { trackEvent, trackError } from "@/lib/telemetry";
 *   trackEvent("MyEvent", { key: "value" });
 *
 * ## Usage from inline scripts (is:inline)
 *   window.__telemetry?.trackEvent("MyEvent", { key: "value" });
 */
import { ApplicationInsights, SeverityLevel } from "@microsoft/applicationinsights-web";
import type { Metric } from "web-vitals";

let appInsights: ApplicationInsights | null = null;

// ---------------------------------------------------------------------------
// Public helpers — safe to call even before init (calls are no-ops)
// ---------------------------------------------------------------------------

/** Track a named custom event with optional properties. */
export function trackEvent(name: string, properties?: Record<string, unknown>): void {
  const eventProperties = withAgentDriven({ page: location.pathname, ...properties });
  appInsights?.trackEvent({ name, properties: eventProperties });
  recordTestTelemetry({
    data: {
      baseType: "EventData",
      baseData: {
        name,
        properties: eventProperties,
      },
    },
  });
}

/** Track an exception with optional context properties. */
export function trackError(error: unknown, properties?: Record<string, string>): void {
  const err = error instanceof Error ? error : new Error(String(error));
  const errorProperties = isAgentDrivenSession()
    ? { page: location.pathname, ...properties, agentDriven: "true" }
    : { page: location.pathname, ...properties };
  appInsights?.trackException({
    exception: err,
    severityLevel: SeverityLevel.Error,
    properties: errorProperties,
  });
}

/** Track a numeric metric (e.g. Core Web Vitals). */
export function trackMetric(name: string, average: number, properties?: Record<string, string>): void {
  const metricProperties = isAgentDrivenSession()
    ? { page: location.pathname, ...properties, agentDriven: "true" }
    : { page: location.pathname, ...properties };
  appInsights?.trackMetric({ name, average, properties: metricProperties });
  recordTestTelemetry({
    data: {
      baseType: "MetricData",
      baseData: {
        metrics: [{ name, value: average }],
        properties: metricProperties,
      },
    },
  });
}

// ---------------------------------------------------------------------------
// Initialisation
// ---------------------------------------------------------------------------

export function initTelemetry(): ApplicationInsights | null {
  const connectionString = import.meta.env.PUBLIC_APP_INSIGHTS_CONNECTION_STRING;

  if (!connectionString) {
    console.warn("[telemetry] PUBLIC_APP_INSIGHTS_CONNECTION_STRING not set — skipping App Insights initialization.");
    return null;
  }

  if (appInsights) return appInsights;

  appInsights = new ApplicationInsights({
    config: {
      connectionString,
      enableAutoRouteTracking: true,   // Track SPA-style navigations
      disableFetchTracking: false,     // Track fetch requests
      enableCorsCorrelation: false,    // Avoid CORS issues on static sites
      disableAjaxTracking: false,      // Track XMLHttpRequests
      autoTrackPageVisitTime: true,    // Track time spent on pages
      disableCookiesUsage: true,       // Avoid setting Forgebook-specific browser cookies
    },
  });

  appInsights.loadAppInsights();
  tagAutomatedTraffic(appInsights);
  tagAgentDrivenTraffic(appInsights);
  const pageProperties = withAgentDriven({ page: location.pathname });
  appInsights.trackPageView({ properties: pageProperties });
  recordTestTelemetry({
    data: {
      baseType: "PageviewData",
      baseData: {
        properties: pageProperties,
      },
    },
  });

  trackClicks(appInsights);
  trackScrollDepth(appInsights);
  trackWebVitals();
  exposeGlobalBridge();

  return appInsights;
}

export function getAppInsights(): ApplicationInsights | null {
  return appInsights;
}

// ---------------------------------------------------------------------------
// Global bridge for inline scripts (is:inline cannot use ES imports)
// ---------------------------------------------------------------------------

declare global {
  interface Window {
    __telemetry?: {
      trackEvent: typeof trackEvent;
      trackError: typeof trackError;
      trackMetric: typeof trackMetric;
      /** Flush the SDK buffer — useful for testing and devtools debugging. */
      flush: () => void;
    };
    /** Test-only hook populated by Playwright before page scripts run. */
    __forgebookTelemetryTestCapture?: Array<Record<string, unknown>>;
  }
}

function recordTestTelemetry(envelope: Record<string, unknown>): void {
  window.__forgebookTelemetryTestCapture?.push(envelope);
}

function isAgentDrivenSession(): boolean {
  try {
    return window.sessionStorage.getItem("forgebook-agent-driven") === "true";
  } catch {
    return false;
  }
}

function withAgentDriven(properties: Record<string, unknown>): Record<string, unknown> {
  return isAgentDrivenSession() ? { ...properties, agentDriven: "true" } : properties;
}

function exposeGlobalBridge(): void {
  window.__telemetry = {
    trackEvent,
    trackError,
    trackMetric,
    flush: () => { appInsights?.flush(); },
  };
}

// ---------------------------------------------------------------------------
// Automated traffic — tagged, never dropped
// ---------------------------------------------------------------------------

const SYNTHETIC_SOURCE_TAG = "ai.operation.syntheticSource";

type NavigatorWithClientHints = Navigator & {
  userAgentData?: { brands?: ReadonlyArray<{ brand: string }> };
};

/** Lists the automation signals this browser reports, e.g. ["webdriver", "headless"]. */
function detectAutomation(): string[] {
  const nav = navigator as NavigatorWithClientHints;
  const signals: string[] = [];
  if (nav.webdriver) signals.push("webdriver");
  // Client hints are Chromium-only; the user-agent string covers every other browser.
  const headlessBrand = nav.userAgentData?.brands?.some(({ brand }) => brand === "HeadlessChrome");
  if (headlessBrand || /\bHeadlessChrome\//.test(nav.userAgent)) signals.push("headless");
  return signals;
}

/** Marks every telemetry item from an automated browser as synthetic traffic. */
function tagAutomatedTraffic(ai: ApplicationInsights): void {
  const signals = detectAutomation();
  if (signals.length === 0) return;

  const syntheticSource = `Automation: ${signals.join(", ")}`;
  ai.addTelemetryInitializer((item) => {
    item.tags = item.tags ?? {};
    item.tags[SYNTHETIC_SOURCE_TAG] = syntheticSource;
  });
}

/** Adds an agent-driven dimension to SDK-generated telemetry for a marked tab session. */
function tagAgentDrivenTraffic(ai: ApplicationInsights): void {
  if (!isAgentDrivenSession()) return;

  ai.addTelemetryInitializer((item) => {
    item.baseData = item.baseData ?? {};
    item.baseData.properties = {
      ...item.baseData.properties,
      agentDriven: "true",
    };
  });
}

// ---------------------------------------------------------------------------
// Click tracking — distinguishes outbound links
// ---------------------------------------------------------------------------

/**
 * Resolves the element a click landed on. Scripts can dispatch clicks on
 * `document` or a text node, neither of which has `closest()`.
 */
function clickedElement(target: EventTarget | null): Element | null {
  if (target instanceof Element) return target;
  return target instanceof Node ? target.parentElement : null;
}

/** Returns the external hostname for an outbound href, or undefined for same-origin or unparseable links. */
function outboundHostname(href: string): string | undefined {
  try {
    const url = new URL(href, location.origin);
    return url.origin === location.origin ? undefined : url.hostname;
  } catch {
    return undefined;
  }
}

/** Tracks clicks on buttons, links, and elements with [data-track-click]. */
function trackClicks(ai: ApplicationInsights): void {
  document.addEventListener("click", (e) => {
    const target = clickedElement(e.target)?.closest<HTMLElement>(
      "button, a, [data-track-click]"
    );
    if (!target) return;

    const label =
      target.getAttribute("data-track-click") ||
      target.getAttribute("aria-label") ||
      target.textContent?.trim().slice(0, 80) ||
      "unknown";

    const tag = target.tagName.toLowerCase();
    const href = (target instanceof HTMLAnchorElement && target.href) || undefined;

    // Distinguish outbound (external) links from internal clicks
    const destination = href ? outboundHostname(href) : undefined;
    const isOutbound = destination !== undefined;

    const name = isOutbound ? "OutboundClick" : "Click";
    const properties = withAgentDriven({
      label,
      tag,
      href,
      page: location.pathname,
      ...(isOutbound && { destination }),
    });

    ai.trackEvent({ name, properties });
    recordTestTelemetry({
      data: {
        baseType: "EventData",
        baseData: { name, properties },
      },
    });
  });
}

// ---------------------------------------------------------------------------
// Scroll depth tracking
// ---------------------------------------------------------------------------

/** Fires custom events at 25 / 50 / 75 / 100 % scroll thresholds (once each per page). */
function trackScrollDepth(ai: ApplicationInsights): void {
  const thresholds = [25, 50, 75, 100];
  const reached = new Set<number>();

  function getScrollPercent(): number {
    const docHeight = document.documentElement.scrollHeight - window.innerHeight;
    if (docHeight <= 0) return 100;
    return Math.round((window.scrollY / docHeight) * 100);
  }

  function onScroll(): void {
    const pct = getScrollPercent();
    for (const t of thresholds) {
      if (pct >= t && !reached.has(t)) {
        reached.add(t);
        ai.trackEvent({
          name: "ScrollDepth",
          properties: withAgentDriven({
            threshold: t,
            page: location.pathname,
          }),
        });
        recordTestTelemetry({
          data: {
            baseType: "EventData",
            baseData: {
              name: "ScrollDepth",
              properties: withAgentDriven({
                threshold: t,
                page: location.pathname,
              }),
            },
          },
        });
      }
    }

    // All thresholds hit — stop listening
    if (reached.size === thresholds.length) {
      window.removeEventListener("scroll", onScroll, { capture: true } as EventListenerOptions);
    }
  }

  window.addEventListener("scroll", onScroll, { passive: true });
}

// ---------------------------------------------------------------------------
// Core Web Vitals (LCP, INP, CLS, FCP, TTFB)
// ---------------------------------------------------------------------------

async function trackWebVitals(): Promise<void> {
  try {
    const { onLCP, onINP, onCLS, onFCP, onTTFB } = await import("web-vitals");

    const send = ({ name, value, rating, navigationType, navigationURL }: Metric) => {
      const page = navigationURL ? new URL(navigationURL, location.href).pathname : location.pathname;
      trackMetric(`WebVital_${name}`, value, { page, rating, navigationType });
    };

    onLCP(send);
    onINP(send);
    onCLS(send);
    onFCP(send);
    onTTFB(send);
  } catch {
    // web-vitals not available — skip silently
  }
}
