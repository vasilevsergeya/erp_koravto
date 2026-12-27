import { useReloadPosition } from "./reloadPosition";
import React, { useCallback, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { flushSync } from "react-dom";
import {
  QueryClient,
  QueryClientProvider,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import {
  MantineProvider,
  Menu,
  TextInput,
  PasswordInput,
  Button,
  Alert,
  Badge,
  Loader,
  Select,
  Popover,
} from "@mantine/core";
import { useTranslation } from "react-i18next";
import { useMediaQuery } from "@mantine/hooks";
import {
  ChartColumn,
  ClipboardList,
  Truck,
  Store,
  CarFront,
  BookOpen,
  Boxes,
  Images,
  Tags,
  UsersRound,
  ListChecks,
  Coins,
  Wallet,
  Car,
  Contact,
  ShoppingBag,
  ClipboardCheck,
  ChevronDown,
  MessageSquare,
  ShoppingCart,
  PackageSearch,
  Mail,
  LayoutDashboard,
  Settings,
  LogOut,
  Users,
  ArrowRight,
  ShieldCheck,
  ChevronRight,
  Link2,
  CheckCircle2,
  KeyRound,
  Bell,
  Sparkles,
  PanelLeftClose,
  PanelLeftOpen,
} from "lucide-react";
import "@mantine/core/styles.css";
import "./i18n";
import "./style.css";
import { CatalogModels, Nomenclature, NomenclatureCount } from "./Nomenclature";
import { Directory, directoryPaths, isDirectory } from "./Directories";
import { Proxies } from "./Proxies";
import { Procurement } from "./Procurement";
import { OnecOrders } from "./OnecOrders";
import { Ems } from "./Ems";
import { StoreAdmin } from "./StoreAdmin";
import { ShopifyCheckouts } from "./ShopifyCheckouts";
import { GmailSettings } from "./GmailSettings";
import { PayPalJournal, PayPalSettings } from "./PayPal";

import { Inbox } from "./Inbox";
import "./inbox-i18n";
import { TasksPage, TaskDialogs, NotificationBell } from "./Tasks";
import { CustomersPage } from "./Customers";
import { SalesReport } from "./SalesReport";
import { InboxReport } from "./InboxReport";
import { invalidateTeamQueries } from "./team";
import { TeamAdmin, AccessLink } from "./TeamAdmin";
import { AssistantTraining } from "./SalesScript";
import { QuickReplySettings } from "./QuickReplies";
import { IntegrationQueue } from "./IntegrationQueue";
import { AISettings, AIReport } from "./AI";
import {
  NotificationIntegration,
  PersonalNotifications,
  NotificationEvents,
} from "./Notifications";
import "./dialogs-compact.css";
import {
  api,
  ApiError,
  refreshSession,
  SessionExpiredError,
  setSession,
  type User,
  type Setting,
} from "./api";

const client = new QueryClient({
  defaultOptions: {
    queries: {
      retry: (count, error) =>
        !(error instanceof ApiError && error.status === 401) && count < 1,
      refetchOnWindowFocus: true,
    },
  },
});
const stamp = (value: string | null) =>
  value
    ? new Intl.DateTimeFormat("ru-RU", {
        dateStyle: "short",
        timeStyle: "short",
        timeZone: "Asia/Seoul",
      }).format(new Date(value))
    : "—";
const errText = (error: unknown) =>
  error instanceof Error ? error.message : String(error);

function Brand() {
  return (
    <div className="brand">
      <span className="brand-icon">
        K<span />
      </span>
      <div>
        KORAVTO<small>CRM WORKSPACE</small>
      </div>
    </div>
  );
}

function Auth({
  user,
  onUser,
}: {
  user: User | null;
  onUser: (user: User) => void;
}) {
  const { t } = useTranslation();
  const [email, emailSet] = useState("");
  const [password, passwordSet] = useState("");
  const [error, errorSet] = useState("");
  const [busy, busySet] = useState(false);
  const passwordStep = !!user?.must_change_password;
  async function submit(event: React.FormEvent) {
    event.preventDefault();
    errorSet("");
    busySet(true);
    try {
      const path = !user ? "/api/auth/login" : "/api/auth/password";
      const body = !user ? { email, password } : { password };
      const next = await api<User>(path, "POST", body);
      passwordSet("");
      onUser(next);
    } catch (e) {
      errorSet(errText(e));
    } finally {
      busySet(false);
    }
  }
  const title = !user ? t("signIn") : t("passwordTitle");
  const hint = !user ? t("signInHint") : t("passwordHint");
  return (
    <div className="auth-layout">
      <aside className="auth-story">
        <Brand />
        <div className="story-center">
          <div className="eyebrow">KOREAN PARTS · TEAM</div>
          <h1>
            Ближе к клиентам.
            <br />
            <span>Вместе в работе.</span>
          </h1>
          <p>
            Единое пространство для общения
            <br />и ежедневных задач команды.
          </p>
          <div className="story-graphic">
            <div className="graphic-line" />
            <div className="graphic-card">
              <MessageSquare size={22} />
              <span>
                Разговор начинается
                <br />
                <b>с внимания</b>
              </span>
              <span className="graphic-dot" />
            </div>
            <div className="graphic-small">
              <CheckCircle2 size={18} /> На связи с командой
            </div>
          </div>
        </div>
        <div className="story-foot">KORAVTO / 2026</div>
      </aside>
      <main className="auth-main">
        <div className="mobile-brand">
          <Brand />
        </div>
        <div className="auth-card">
          <div className="auth-symbol">
            {user ? <ShieldCheck /> : <KeyRound />}
          </div>
          <div className="eyebrow dark">{t(user ? "security" : "authTag")}</div>
          <h2>{title}</h2>
          <p className="muted">{hint}</p>
          {error && (
            <Alert color="red" mb="md" role="alert">
              {error}
            </Alert>
          )}
          <form onSubmit={submit}>
            {!user && (
              <TextInput
                label={t("email")}
                type="email"
                autoComplete="username"
                value={email}
                onChange={(e) => emailSet(e.currentTarget.value)}
                required
                size="md"
                mb="md"
              />
            )}
            <PasswordInput
              label={t(passwordStep ? "newPassword" : "password")}
              autoComplete={passwordStep ? "new-password" : "current-password"}
              value={password}
              minLength={passwordStep ? 7 : 1}
              onChange={(e) => passwordSet(e.currentTarget.value)}
              required
              size="md"
              mb="lg"
            />
            <Button
              type="submit"
              fullWidth
              size="md"
              loading={busy}
              rightSection={<ArrowRight size={17} />}
            >
              {t(!user ? "login" : "savePassword")}
            </Button>
          </form>
          <div className="security-foot">
            <ShieldCheck size={14} />
            {t("securityFoot")}
          </div>
        </div>
      </main>
    </div>
  );
}

function SettingField({
  item,
  onSaved,
}: {
  item: Setting;
  onSaved: () => void;
}) {
  const { t } = useTranslation();
  const [value, setValue] = useState(item.is_secret ? "" : String(item.value));
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  useEffect(() => {
    setValue(item.is_secret ? "" : String(item.value));
  }, [item.value, item.is_secret]);
  async function save(next = value) {
    setBusy(true);
    setMessage("");
    try {
      await api("/api/settings/" + item.key, "PUT", {
        value: item.type === "integer" ? Number(next) : next,
      });
      if (item.is_secret) setValue("");
      onSaved();
      setMessage(t("saved"));
    } catch (e) {
      setMessage(errText(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="setting-row">
      <div className="setting-label">
        <label htmlFor={item.key}>{t(item.key)}</label>
        {item.is_secret && (
          <span className={item.is_set ? "secret-set" : "muted"}>
            {item.is_set ? String(item.value) : t("notConfigured")}
          </span>
        )}
      </div>
      <div className="setting-control">
        {item.is_secret ? (
          <PasswordInput
            id={item.key}
            aria-label={t(item.key)}
            value={value}
            onChange={(e) => setValue(e.currentTarget.value)}
            placeholder={t("replaceSecret")}
            autoComplete="new-password"
          />
        ) : (
          <TextInput
            id={item.key}
            aria-label={t(item.key)}
            value={value}
            onChange={(e) => setValue(e.currentTarget.value)}
            type={item.type === "integer" ? "number" : "text"}
          />
        )}
        <Button
          variant="light"
          loading={busy}
          disabled={item.is_secret && !value}
          onClick={() => void save()}
        >
          {t("save")}
        </Button>
        {item.is_secret && item.is_set && (
          <Button
            variant="subtle"
            color="gray"
            onClick={() => void save("")}
            aria-label={t("clearSecret")}
          >
            ×
          </Button>
        )}
      </div>
      {message && (
        <small className="field-feedback" role="status">
          {message}
        </small>
      )}
    </div>
  );
}

type WazzupStatus = {
  last_test_at: string | null;
  last_webhook_at: string | null;
  pending: number;
  events: {
    id: string;
    state: string;
    created_at: string;
    error: string | null;
  }[];
};
type CheckResult = {
  channels: {
    channelId: string;
    name: string | null;
    transport: string;
    state: string;
  }[];
  subscribed: boolean;
  has_other_subscription: boolean;
};
type CatalogHealth = {
  last_success_at?: string;
  last_error_at?: string;
  last_error_code?: string;
  last_error_label?: string;
  failures?: number;
  warning?: string;
  readable?: boolean;
};

function SettingsPage({ catalog }: { catalog?: CatalogHealth }) {
  const { t } = useTranslation();
  const query = useQueryClient();
  useEffect(() => {
    if (location.pathname === "/settings/gmail")
      document.getElementById("gmail")?.scrollIntoView();
    if (location.pathname === "/settings/paypal")
      document.getElementById("paypal")?.scrollIntoView();
  }, []);
  const settings = useQuery({
    queryKey: ["settings"],
    queryFn: () => api<Setting[]>("/api/settings"),
  });
  const status = useQuery({
    queryKey: ["wazzup-status"],
    queryFn: () => api<WazzupStatus>("/api/settings/wazzup/status"),
    refetchInterval: 5000,
  });
  const [connection, setConnection] = useState<CheckResult | null>(null);
  const [busy, setBusy] = useState("");
  const [feedback, setFeedback] = useState("");
  const refresh = () => {
    void query.invalidateQueries({ queryKey: ["settings"] });
  };
  async function check() {
    setBusy("check");
    setFeedback("");
    try {
      const result = await api<CheckResult>(
        "/api/settings/wazzup/check",
        "POST",
      );
      setConnection(result);
    } catch (e) {
      setFeedback(errText(e));
    } finally {
      setBusy("");
    }
  }
  async function subscribe(replace = false) {
    setBusy("subscribe");
    setFeedback("");
    try {
      const result = await api<{ ok: boolean }>(
        "/api/settings/wazzup/subscribe",
        "POST",
        { replace_existing: replace },
      );
      setFeedback(t(result.ok ? "subscribed" : "notSubscribed"));
      await check();
    } catch (e) {
      if (e instanceof ApiError && e.status === 409 && !replace) {
        if (window.confirm(t("otherSubscription"))) {
          await subscribe(true);
          return;
        }
      } else setFeedback(errText(e));
    } finally {
      setBusy("");
    }
  }
  return (
    <div className="settings-page">
      <PayPalSettings />
      <section className="surface settings-card">
        <h3>Каталог запчастей</h3>
        {catalog?.warning && <Alert color="red">{catalog.warning}</Alert>}
        <div className="metrics">
          <div><small>Последняя успешная проверка</small><b>{stamp(catalog?.last_success_at || null)}</b></div>
          <div><small>Последняя ошибка</small><b>{stamp(catalog?.last_error_at || null)}</b>
            {catalog?.last_error_label && <small>{catalog.last_error_label}</small>}
            <small>{catalog?.last_error_code || "—"}</small></div>
          <div><small>Ошибок подряд</small><b>{catalog?.failures ?? 0}</b></div>
        </div>
      </section>
      <section className="surface settings-card">
        <div className="card-heading">
          <span className="integration-icon">
            <MessageSquare />
          </span>
          <div>
            <h3>{t("wazzup")}</h3>
            <p>{t("wazzupHint")}</p>
          </div>
          {connection && (
            <Badge color={connection.subscribed ? "teal" : "gray"}>
              {t(connection.subscribed ? "subscribed" : "notSubscribed")}
            </Badge>
          )}
        </div>
        <div className="notice quiet">
          <ShieldCheck size={17} />
          {t("secretsHint")}
        </div>
        <IntegrationQueue />
        {settings.error && <Alert color="red">{errText(settings.error)}</Alert>}
        {settings.data
          ?.filter((s) => s.key === "wazzup.api_key")
          .map((s) => (
            <SettingField key={s.key} item={s} onSaved={refresh} />
          ))}
        {connection?.channels.length ? (
          <div className="setting-row">
            <Select
              label={t("wazzup.default_channel_id")}
              value={String(
                settings.data?.find(
                  (s) => s.key === "wazzup.default_channel_id",
                )?.value || "",
              )}
              data={connection.channels.map((c) => ({
                value: c.channelId,
                label: (c.name || c.transport || c.channelId) + " · " + c.state,
              }))}
              onChange={(value) => {
                void api("/api/settings/wazzup.default_channel_id", "PUT", {
                  value: value || "",
                })
                  .then(refresh)
                  .catch((e) => setFeedback(errText(e)));
              }}
            />
          </div>
        ) : null}
        <div className="integration-actions">
          <Button
            variant="default"
            loading={busy === "check"}
            disabled={!!busy}
            leftSection={<Link2 size={16} />}
            onClick={() => void check()}
          >
            {t("testConnection")}
          </Button>
          <Button
            loading={busy === "subscribe"}
            disabled={!!busy}
            onClick={() => void subscribe()}
          >
            {t("subscribe")}
          </Button>
        </div>
        {feedback && (
          <Alert mt="md" role="status">
            {feedback}
          </Alert>
        )}
        {connection && (
          <div className="channel-list">
            {connection.channels.length
              ? connection.channels.map((c) => (
                  <Badge
                    key={c.channelId}
                    variant="light"
                    color={c.state === "active" ? "teal" : "orange"}
                  >
                    {c.transport} · {c.state}
                  </Badge>
                ))
              : t("noChannels")}
          </div>
        )}
        <div className="metrics">
          {[
            [t("lastTest"), stamp(status.data?.last_test_at || null)],
            [t("lastWebhook"), stamp(status.data?.last_webhook_at || null)],
            [t("pending"), status.data?.pending ?? 0],
          ].map(([label, value]) => (
            <div key={String(label)}>
              <small>{label}</small>
              <b>{value}</b>
            </div>
          ))}
        </div>
      </section>
      <GmailSettings />
      <section className="surface settings-card">
        <h3>Shopify · Fuelparts</h3>
        {settings.data?.filter((s) => s.key === "shopify.fuelparts_token")
          .map((s) => <SettingField key={s.key} item={s} onSaved={refresh} />)}
      </section>
      <section className="surface settings-card" id="parts-pricing">
        <h3>{t("partsPricing")}</h3>
        <p className="muted">{t("partsPricingHint")}</p>
        {settings.data
          ?.filter((s) => s.key === "pricing.mobis_usd_formula")
          .map((s) => (
            <SettingField key={s.key} item={s} onSaved={refresh} />
          ))}
      </section>
      <QuickReplySettings />
      <section className="surface settings-card">
        <h3>Клиенты и заказы · 1С</h3>
        <p className="muted">
          Имя клиента и номера реализаций по телефону WhatsApp. Данные
          обновляются автоматически каждые 15 минут и кнопкой в карточке
          клиента.
        </p>
        {settings.data
          ?.filter((s) => s.key.startsWith("onec."))
          .map((s) => (
            <SettingField key={s.key} item={s} onSaved={refresh} />
          ))}
      </section>
      <section className="surface settings-card">
        <h3>Правила диалогов</h3>
        {settings.data
          ?.filter((s) => s.key.startsWith("inbox."))
          .map((s) => (
            <SettingField key={s.key} item={s} onSaved={refresh} />
          ))}
      </section>
      <section className="surface settings-card">
        <h3>Напоминания о задачах</h3>
        {settings.data
          ?.filter((s) => s.key.startsWith("tasks."))
          .map((s) => (
            <SettingField key={s.key} item={s} onSaved={refresh} />
          ))}
      </section>
      <section className="surface events-card">
        <h3>{t("eventLog")}</h3>
        {!status.data?.events.length ? (
          <p className="muted">{t("noEvents")}</p>
        ) : (
          <div className="event-list">
            {status.data.events.map((e) => (
              <div key={e.id}>
                <span className={"event-dot " + e.state} />
                <span>{t(e.state)}</span>
                <small>{stamp(e.created_at)}</small>
                {e.error && <small>{e.error}</small>}
              </div>
            ))}
          </div>
        )}
      </section>
      <AISettings
        keyControl={settings.data
          ?.filter((s) => s.key === "openai.api_key")
          .map((s) => (
            <SettingField key={s.key} item={s} onSaved={refresh} />
          ))}
      />
      <NotificationIntegration
        controls={settings.data
          ?.filter(
            (s) => s.key.startsWith("smtp.") || s.key.startsWith("telegram."),
          )
          .map((s) => (
            <SettingField key={s.key} item={s} onSaved={refresh} />
          ))}
      />
    </div>
  );
}

function ProfileSettings({
  user,
  onSave,
}: {
  user: User;
  onSave: (value: User) => void;
}) {
  const { t } = useTranslation("v1");
  const [name, setName] = useState(user.display_name);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState(false);

  async function save(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const updated = await api<User>("/api/auth/profile", "PUT", {
        display_name: name.trim(),
      });
      onSave(updated);
      setName(updated.display_name);
      setSaved(true);
    } catch (error) {
      setError(errText(error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="surface settings-card profile-settings" onSubmit={save}>
      <TextInput
        label={t("employeeName")}
        value={name}
        required
        maxLength={100}
        onChange={(event) => {
          setName(event.currentTarget.value);
          setSaved(false);
        }}
      />
      <Button
        type="submit"
        loading={busy}
        disabled={!name?.trim() || name.trim() === user.display_name}
      >
        Сохранить имя
      </Button>
      {error && <Alert color="red">{error}</Alert>}
      {saved && <small role="status">Имя сохранено</small>}
    </form>
  );
}

const pagePaths = {
  ...directoryPaths,
  inbox: "/",
  mail: "/mail",
  boards: "/tasks",
  onecOrders: "/orders",
  suppliers: "/procurement/suppliers",
  supplyRequests: "/procurement/requests",
  paypalJournal: "/finance/paypal",
  shopifyCheckouts: "/abandoned-checkouts",
  nomenclature: "/nomenclature",
  catalogModels: "/database/models",
  customers: "/customers",
  preferences: "/notifications",
  inboxReport: "/reports/inbox",
  employees: "/employees",
  aiReport: "/reports/ai",
  assistantTraining: "/assistant-training",
  settings: "/settings",
  storeSettings: "/store/settings",
  storeOrders: "/store/orders",
  storeEms: "/store/ems",
  salesSummary: "/reports/sales",
  proxies: "/administration/proxies",
} as const;

type Page = keyof typeof pagePaths;
type MenuPage = { id: Page; icon?: typeof Store; label?: string };
type NavigationItem = { icon: typeof Store } & (
  { id: Page } | { id: string; items: MenuPage[] }
);

const directoryGroups: { title: string; items: MenuPage[] }[] = [
  { title: "goodsGroup", items: [
    { id: "nomenclature", icon: PackageSearch },
    { id: "partTypes", icon: Boxes },
    { id: "carBrands", icon: Car },
    { id: "catalogModels", icon: CarFront },
    { id: "partMedia", icon: Images },
  ] },
  { title: "partiesGroup", items: [
    { id: "customers", icon: Users },
    { id: "suppliers", icon: Store },
    { id: "customerTypes", icon: Contact },
    { id: "customerSegments", icon: UsersRound },
    { id: "customerTags", icon: Tags },
  ] },
  { title: "directoryTrade", items: [
    { id: "salesChannels", icon: ShoppingBag },
    { id: "orderStatuses", icon: ClipboardList },
    { id: "procurementStatuses", icon: ListChecks },
    { id: "requestStatuses", icon: ClipboardCheck },
    { id: "currencies", icon: Coins },
  ] },
];

const navigation: NavigationItem[] = [
  { id: "inbox", icon: MessageSquare },
  { id: "mail", icon: Mail },
  { id: "boards", icon: LayoutDashboard },
  { id: "onecOrders", icon: ClipboardList },
  { id: "procurement", icon: Truck, items: [
    { id: "suppliers", icon: Store },
    { id: "supplyRequests", icon: ClipboardList },
  ] },
  { id: "shopifyCheckouts", icon: ShoppingCart },
  { id: "financeMenu", icon: Wallet, items: [{ id: "paypalJournal", icon: Coins }] },
  { id: "directories", icon: BookOpen, items: directoryGroups.flatMap(group => group.items) },
  { id: "customers", icon: Users },
  { id: "preferences", icon: Bell },
  { id: "inboxReport", icon: LayoutDashboard },
  { id: "employees", icon: Users },
  { id: "aiReport", icon: Sparkles },
  { id: "assistantTraining", icon: Sparkles },
  { id: "settings", icon: Settings },
  { id: "storeMenu", icon: ShoppingCart, items: [
    { id: "storeSettings", label: "settings" },
    { id: "storeOrders" },
    { id: "storeEms", label: "Отправки EMS" },
  ] },
  { id: "reportsMenu", icon: ChartColumn, items: [{ id: "salesSummary", icon: ChartColumn }] },
  { id: "administration", icon: ShieldCheck, items: [{ id: "proxies", icon: Link2 }] },
];

function workspacePage(): Page {
  const path = location.pathname;
  if (path === "/settings/gmail" || path === "/settings/paypal") return "settings";
  if (path.startsWith("/customers/")) return "customers";
  if (path.startsWith("/tasks/")) return "boards";
  return (Object.keys(pagePaths) as Page[]).find(id => pagePaths[id] === path) ?? "inbox";
}

function plainClick(e: React.MouseEvent<HTMLAnchorElement>) {
  return e.button === 0 && !e.ctrlKey && !e.metaKey && !e.shiftKey && !e.altKey;
}

function Workspace({
  user,
  onLogout,
  onUser,
}: {
  user: User;
  onLogout: () => void;
  onUser: (value: User) => void;
}) {
  const { t } = useTranslation();
  const [requestedPage, setPage] = useState(workspacePage);
  const narrowMenu = useMediaQuery("(max-width: 760px)");
  const sidebar = React.useRef<HTMLElement>(null);
  const position = useReloadPosition(user.id, "workspace", () => ({
    y: window.scrollY, navY: sidebar.current?.scrollTop ?? 0, navX: sidebar.current?.scrollLeft ?? 0,
  }));
  React.useLayoutEffect(() => {
    if (!position) return;
    sidebar.current?.scrollTo(position.navX, position.navY);
    if (!position.y) return;
    // The page can grow after the initial render as data arrives.
    const events = ["pointerdown", "wheel", "keydown", "touchstart", "popstate"];
    const observer = new ResizeObserver(() => {
      window.scrollTo(0, position.y);
      if (Math.abs(window.scrollY - position.y) < 1) stop();
    });
    const timer = window.setTimeout(stop, 8000);
    function stop() {
      observer.disconnect();
      clearTimeout(timer);
      for (const event of events)
        window.removeEventListener(event, stop);
    }
    for (const event of events)
      window.addEventListener(event, stop, { passive: true });
    observer.observe(document.body);
    return stop;
  }, [position]);
  function canOpen(id: Page) {
    if (["salesSummary", "paypalJournal", "proxies", "employees", "aiReport", "assistantTraining", "storeSettings"].includes(id))
      return user.role === "admin";
    if (["onecOrders", "suppliers", "supplyRequests", "salesChannels", "orderStatuses",
      "procurementStatuses", "requestStatuses", "currencies"].includes(id))
      return user.role === "admin" || user.role === "manager";
    if (id === "inboxReport") return user.role !== "staff";
    return true;
  }
  const page = canOpen(requestedPage) ? requestedPage : "inbox";
  function navigate(e: React.MouseEvent<HTMLAnchorElement>) {
    if (!plainClick(e)) return;
    e.preventDefault();
    if (e.currentTarget.href === location.href) return;
    history.pushState({}, "", e.currentTarget.href);
    // Let open customer cards and other nested views follow the new URL too.
    window.dispatchEvent(new PopStateEvent("popstate", { state: history.state }));
    window.scrollTo(0, 0);
  }
  const integration = useQuery({
    queryKey: ["integration-health"],
    queryFn: () =>
      api<{ catalog?: CatalogHealth; warnings: { code: string; text: string }[] }>(
        "/api/integrations/health",
      ),
    enabled: user.role === "admin",
    refetchInterval: 60000,
    retry: false,
  });
  const warnings =
    integration.data?.warnings.filter(
      (w) => !["webhook_silent", "subscription_repaired"].includes(w.code),
    ) || [];
  const query = useQueryClient();
  const counters = useQuery({
    queryKey: ["conversation-counts", user.id],
    queryFn: () => api<Record<string, number>>("/api/conversations/counts"),
    refetchInterval: 15000,
  });
  const mailCounts = useQuery({
    queryKey: ["conversation-counts", "mail-nav", user.id],
    queryFn: () => api<Record<string, number>>("/api/conversations/counts?medium=email"),
    refetchInterval: 15000,
  });
  const navCounts: Record<string, number | undefined> = {
    inbox: counters.data?.unanswered,
    mail: mailCounts.data?.waiting_us,
    boards: counters.data?.open_tasks,
  };
  const health = useQuery({
    queryKey: ["health"],
    queryFn: () => api<{ ok: boolean }>("/health"),
    refetchInterval: 15000,
  });
  useEffect(() => {
    let socket: WebSocket;
    let timer: ReturnType<typeof setTimeout>;
    let disposed = false;
    let delay = 3000;
    function connect() {
      if (disposed) return;
      socket = new WebSocket(
        location.origin.replace(/^http/, "ws") + "/api/ws",
      );
      socket.onopen = () => {
        delay = 3000;
        void query.invalidateQueries();
      };
      socket.onmessage = (event) => {
        try {
          const payload = JSON.parse(event.data);
          if (payload.type === "team.changed") {
            if (payload.employee_id === user.id)
              void refreshSession().catch(() => {});
            void invalidateTeamQueries(query);
          }
          if (payload.type === "quick_replies.changed") void query.invalidateQueries({ queryKey: ["reply-templates"] });
          if (payload.type === "quick_replies.changed")
            void query.invalidateQueries({ queryKey: ["quick-replies"] });
          if (payload.type === "integrations.changed")
            void query.invalidateQueries({ queryKey: ["integration-health"] });
          if (
            payload.type === "messages.changed" ||
            payload.type === "tasks.changed" ||
            payload.type === "customers.changed" ||
            payload.type === "ai.changed" ||
            payload.type === "notifications.changed"
          ) {
            void query.invalidateQueries({ queryKey: ["conversations"] });
            void query.invalidateQueries({ queryKey: ["messages"] });
            void query.invalidateQueries({ queryKey: ["conversation"] });
            void query.invalidateQueries({ queryKey: ["conversation-counts"] });
            for (const key of [
              "ai-draft",
              "notifications",
              "notification-deliveries",
            ])
              void query.invalidateQueries({ queryKey: [key] });
            for (const key of [
              "customers",
              "customer",
              "profile-note",
              "counterparties",
            ])
              void query.invalidateQueries({ queryKey: [key] });
            if (
              payload.type === "tasks.changed" ||
              payload.type === "customers.changed" ||
              payload.type === "ai.changed" ||
              payload.type === "notifications.changed"
            ) {
              for (const key of [
                "tasks",
                "task",
                "task-report",
                "notifications",
                "boards",
                "task-types",
              ])
                void query.invalidateQueries({ queryKey: [key] });
            }
          }
        } catch {
          /* reconnect/poll provides recovery */
        }
      };
      socket.onclose = async () => {
        if (disposed) return;
        // Includes a rejected upgrade (1006) as well as an expired live socket (1008).
        try {
          await refreshSession();
        } catch (error) {
          if (error instanceof SessionExpiredError) return;
        }
        if (!disposed) {
          timer = setTimeout(connect, delay);
          delay = Math.min(delay * 2, 30000);
        }
      };
    }
    connect();
    return () => {
      disposed = true;
      clearTimeout(timer);
      socket?.close();
    };
  }, [query, user.id]);
  useEffect(() => {
    let lastActivity = Date.now();
    let lastRefresh = 0;
    let renewing = false;
    const tick = () => {
      if (
        document.visibilityState !== "visible" ||
        renewing ||
        Date.now() - lastActivity > 15 * 60_000 ||
        Date.now() - lastRefresh < 5 * 60_000
      )
        return;
      renewing = true;
      lastRefresh = Date.now();
      void refreshSession()
        .catch(() => {
          // Temporary connectivity errors do not log the manager out.
          lastRefresh = Date.now() - 4 * 60_000;
        })
        .finally(() => {
          renewing = false;
        });
    };
    const activity = () => {
      lastActivity = Date.now();
      tick();
    };
    const visible = () => {
      if (document.visibilityState === "visible") activity();
    };
    const events = ["pointerdown", "keydown", "wheel", "touchstart"];
    for (const event of events)
      window.addEventListener(event, activity, { passive: true });
    document.addEventListener("visibilitychange", visible);
    const timer = setInterval(tick, 60_000);
    tick();
    return () => {
      clearInterval(timer);
      for (const event of events) window.removeEventListener(event, activity);
      document.removeEventListener("visibilitychange", visible);
    };
  }, []);
  useEffect(() => {
    const show = () => setPage(location.pathname === "/mail" ? "mail" : "inbox");
    const customer = () => setPage("customers");
    const pop = () => setPage(workspacePage());
    window.addEventListener("crm:conversation", show);
    window.addEventListener("crm:new-conversation", show);
    window.addEventListener("crm:customer", customer);
    window.addEventListener("popstate", pop);
    return () => {
      window.removeEventListener("crm:conversation", show);
      window.removeEventListener("crm:new-conversation", show);
      window.removeEventListener("crm:customer", customer);
      window.removeEventListener("popstate", pop);
    };
  }, []);
  const [mobileTools, setMobileTools] = useState(false);
  const [navCollapsed, setNavCollapsed] = useState(
    () => localStorage.getItem(`crm-navigation:${user.id}`) === "collapsed",
  );
  return (
    <div
      className={
        "workspace " +
        (page === "inbox" || page === "mail" ? "workspace-inbox " : "") +
        (navCollapsed ? "navigation-collapsed" : "")
      }
    >
      <aside className="sidebar">
        <Brand />
        <button
          className="crm-mobile-status"
          aria-expanded={mobileTools}
          title="Уведомления и состояние"
          onClick={() => setMobileTools(!mobileTools)}
        >
          •••
        </button>
        <button
          className="nav-collapse"
          title={navCollapsed ? "Развернуть меню" : "Свернуть меню"}
          aria-label={navCollapsed ? "Развернуть меню" : "Свернуть меню"}
          onClick={() => {
            const next = !navCollapsed;
            setNavCollapsed(next);
            localStorage.setItem(
              `crm-navigation:${user.id}`,
              next ? "collapsed" : "expanded",
            );
          }}
        >
          {navCollapsed ? (
            <PanelLeftOpen size={18} />
          ) : (
            <PanelLeftClose size={18} />
          )}
        </button>
        <div className="nav-label">{t("workspace")}</div>
        <nav ref={sidebar}>
          {navigation.map(p => {
            if ("items" in p) {
              const items = p.items.filter(item => canOpen(item.id));
              if (!items.length) return null;
              const directories = p.id === "directories";
              // Keep the original Customers and Purchasing links highlighted on their own pages.
              const active = items.find(item => item.id === page &&
                !(directories && (page === "customers" || page === "suppliers")));
              const menuLink = (item: MenuPage) => (
                <Menu.Item key={item.id} component="a" href={pagePaths[item.id]} onClick={navigate}
                  leftSection={item.icon && <item.icon size={16} />}
                  aria-current={page === item.id ? "page" : undefined}>
                  {t(item.label ?? item.id)}
                </Menu.Item>
              );
              return (
                <Menu key={p.id} position={directories && narrowMenu ? "bottom" : "right-start"} withinPortal shadow="sm">
                  <Menu.Target>
                    <a role="button" className={"sales-nav-trigger" + (active ? " active" : "")}
                      href={pagePaths[(active ?? items[0]).id]} aria-label={t(p.id)} title={t(p.id)}
                      onClickCapture={e => { if (!plainClick(e)) e.stopPropagation(); }}
                      onClick={e => e.preventDefault()}
                      onKeyDown={e => {
                        if (e.key === " ") {
                          e.preventDefault();
                          e.currentTarget.click();
                        }
                      }}>
                      <p.icon size={19} /><span className="nav-text">{t(p.id)}</span><ChevronDown size={15} />
                    </a>
                  </Menu.Target>
                  <Menu.Dropdown className={directories ? "directory-menu" : undefined}>
                    {directories ? <div className="directory-groups">
                      {directoryGroups.map(group => {
                        const links = group.items.filter(item => canOpen(item.id));
                        return links.length > 0 && (
                          <div key={group.title} role="group" aria-label={t(group.title)}>
                            <Menu.Label>{t(group.title)}</Menu.Label>
                            {links.map(menuLink)}
                          </div>
                        );
                      })}
                    </div> : items.map(menuLink)}
                  </Menu.Dropdown>
                </Menu>
              );
            }
            if (!canOpen(p.id)) return null;
            const count = navCounts[p.id];
            const label = count === undefined ? t(p.id) : `${t(p.id)} · ${count}`;
            return (
              <a key={p.id} href={pagePaths[p.id]} onClick={navigate} title={label} aria-label={label}
                className={page === p.id ? "active" : ""} aria-current={page === p.id ? "page" : undefined}>
                <p.icon size={19} />
                <span className="nav-text">{t(p.id)}</span>
                {count !== undefined ? <span className="nav-count">{count}</span>
                  : page === p.id && <ChevronRight size={16} />}
              </a>
            );
          })}
        </nav>
        <div className="sidebar-bottom">
          <div className="user-avatar">
            {(user.display_name || user.email)[0].toUpperCase()}
          </div>
          <div className="user-meta">
            <b className="sidebar-user-name" title={user.display_name}>
              {user.display_name}
            </b>
            <span className="sidebar-user-email" title={user.email}>
              {user.email}
            </span>
            <small>{t("v1:" + user.role)}</small>
          </div>
          <button
            className="logout"
            aria-label={t("logout")}
            title={t("logout")}
            onClick={onLogout}
          >
            <LogOut size={18} />
          </button>
        </div>
      </aside>
      <main className="main">
        <header className={"topbar" + (mobileTools ? " mobile-open" : "")}>
          <span className="timezone">
            SEOUL ·{" "}
            {new Intl.DateTimeFormat("ru", {
              timeZone: "Asia/Seoul",
              hour: "2-digit",
              minute: "2-digit",
            }).format(new Date())}
          </span>
          <NotificationBell />
          <Popover position="bottom-end" width={320} withinPortal shadow="md">
            <Popover.Target>
              <button
                className={
                  "health " +
                  (warnings.length
                    ? "warning"
                    : health.data?.ok
                      ? "healthy"
                      : "")
                }
              >
                <i />
                {warnings.length
                  ? warnings.some((w) => w.code === "backlog")
                    ? "Очередь задерживается"
                    : "Требуется внимание"
                  : t(
                      health.isLoading
                        ? "checking"
                        : health.data?.ok
                          ? "connected"
                          : "degraded",
                    )}
              </button>
            </Popover.Target>
            <Popover.Dropdown>
              {warnings.length ? (
                warnings.map((w) => <p key={w.code}>{w.text}</p>)
              ) : (
                <small>
                  {health.data?.ok
                    ? "Система работает"
                    : "Проверяем соединение"}
                </small>
              )}
            </Popover.Dropdown>
          </Popover>
        </header>
        <div className="page-body">
          {page !== "inbox" && page !== "mail" && (
            <div className="page-heading">
              <h1>{page==="storeEms"?"Отправки EMS":t(page)}{page === "nomenclature" && <NomenclatureCount />}</h1>
            </div>
          )}
          {page === "inbox" || page === "mail" ? (
            <Inbox key={page} user={user} mail={page === "mail"} />
          ) : page === "proxies" && user.role === "admin" ? (
            <Proxies />
          ) : page === "onecOrders" ? (
            <OnecOrders userId={user.id} />
          ) : page === "suppliers" || page === "supplyRequests" ? (
            <Procurement key={page} directory={page === "suppliers"} user={user} />
          ) : page === "storeEms" ? (
            <Ems admin={user.role==="admin"}/>
          ) : page === "storeOrders" || (page === "storeSettings" && user.role==="admin") ? (
            <StoreAdmin settings={page==="storeSettings"} isAdmin={user.role==="admin"}/>
          ) : page === "nomenclature" ? (
            <Nomenclature />
          ) : page === "catalogModels" ? (
            <CatalogModels />
          ) : isDirectory(page) ? (
            <Directory key={page} page={page} />
          ) : page === "shopifyCheckouts" ? (
            <ShopifyCheckouts />
          ) : page === "boards" ? (
            <TasksPage user={user} />
          ) : page === "customers" ? (
            <CustomersPage user={user} />
          ) : page === "preferences" ? (
            <PersonalNotifications />
          ) : page === "salesSummary" && user.role === "admin" ? (
            <SalesReport />
          ) : page === "paypalJournal" && user.role === "admin" ? (
            <PayPalJournal />
          ) : page === "inboxReport" ? (
            <InboxReport />
          ) : page === "employees" ? (
            <TeamAdmin user={user} />
          ) : page === "assistantTraining" ? (
            user.role === "admin" && <AssistantTraining />
          ) : page === "aiReport" ? (
            <AIReport />
          ) : (
            <>
              <ProfileSettings
                user={user}
                onSave={(updated) => {
                  onUser(updated);
                  void invalidateTeamQueries(query);
                }}
              />
              {user.role === "admin" && <SettingsPage catalog={integration.data?.catalog} />}
            </>
          )}
        </div>
      </main>
      <TaskDialogs user={user} />
      <NotificationEvents />
    </div>
  );
}

function App() {
  const [user, userSet] = useState<User | null>(null);
  const [loading, loadingSet] = useState(true);
  const [error, errorSet] = useState("");
  const [sessionEnded, setSessionEnded] = useState(false);
  const update = useCallback((value: User) => {
    setSession(value);
    setSessionEnded(false);
    userSet(value);
  }, []);
  useEffect(() => {
    const expired = () => {
      // Unmount all query error panels before their rejected promises can render.
      flushSync(() => {
        userSet(null);
        setSessionEnded(true);
      });
      void client.cancelQueries();
      client.clear();
    };
    const refreshed = (event: Event) => {
      const value = (event as CustomEvent<User>).detail;
      userSet(value);
    };
    window.addEventListener("crm:session-expired", expired);
    window.addEventListener("crm:session-updated", refreshed);
    return () => {
      window.removeEventListener("crm:session-expired", expired);
      window.removeEventListener("crm:session-updated", refreshed);
    };
  }, []);
  const load = useCallback(() => {
    loadingSet(true);
    errorSet("");
    api<User>("/api/auth/me")
      .then(update)
      .catch((e) => {
        if (!(e instanceof ApiError && e.status === 401)) errorSet(errText(e));
      })
      .finally(() => loadingSet(false));
  }, [update]);
  useEffect(() => {
    load();
  }, [load]);
  async function logout() {
    try {
      await api("/api/auth/logout", "POST");
    } finally {
      client.clear();
      userSet(null);
      setSession(null);
    }
  }
  if (loading)
    return (
      <div className="loading full">
        <Loader color="teal" />
      </div>
    );
  if (error)
    return (
      <div className="loading full">
        <Alert color="red">
          {error}
          <Button mt="md" onClick={load}>
            Повторить
          </Button>
        </Alert>
      </div>
    );
  if (!user || user.must_change_password)
    return (
      <>
        {sessionEnded && (
          <Alert color="orange" role="status">
            Сессия завершена. Войдите снова — открытый диалог и текст ответа
            сохранены.
          </Alert>
        )}
        <Auth user={user} onUser={update} />
      </>
    );
  return (
    <Workspace user={user} onUser={update} onLogout={() => void logout()} />
  );
}

createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <MantineProvider
      theme={{
        primaryColor: "teal",
        defaultRadius: "md",
        fontFamily:
          'Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", Arial, sans-serif',
        headings: { fontFamily: "inherit" },
      }}
    >
      <QueryClientProvider client={client}>
        {location.hash.startsWith("#access=") ? <AccessLink /> : <App />}
      </QueryClientProvider>
    </MantineProvider>
  </React.StrictMode>,
);
