import { memberOptions, type Member } from "./team";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert,
  Badge,
  Button,
  Checkbox,
  Loader,
  NumberInput,
  Popover,
  Select,
  Table,
  TagsInput,
  TextInput,
} from "@mantine/core";
import { useTranslation } from "react-i18next";
import "./v1-i18n";
import { api } from "./api";
import "./ai.css";
import { SendLanguageMenu, languageName } from "./MessageTools";
import { MarketSettings, confirmOrderStatuses, marketError, type MarketConfig } from "./MarketSettings";

const fail = (e: unknown) => (e instanceof Error ? e.message : String(e));
const intents: Record<string, string> = {
  greeting: "Приветствие",
  order_status: "Статус заказа",
  availability_price: "Наличие и цена",
  shipping: "Доставка",
  payment: "Оплата",
  return_complaint: "Возврат и претензия",
  other: "Другое",
};
const decisions: Record<string, string> = {
  pending: "Ожидает решения",
  sent: "Отправлен без правок",
  edited: "Отправлен с правками",
  rejected: "Отклонён",
  superseded: "Устарел",
  auto_sent: "Автоответ поставлен в очередь",
};
const states: Record<string, string> = {
  queued: "Готовится ответ AI…",
  generating: "Готовится ответ AI…",
  ready: "Черновик готов",
  unavailable: "AI недоступен",
  not_configured: "Ключ OpenAI не настроен",
  disabled: "AI выключен",
  off: "Ответ не нужен",
  escalated: "Нужен ответ менеджера",
  awaiting_script: "Общая редакция скрипта ещё не утверждена",
};
const reasons: Record<string, string> = {
  empty_customer_block: "После нашего ответа клиент ничего не написал.",
  rule_55: "Претензия к детали, требование возврата, компенсации или открытый спор — решает менеджер",
  rule_56: "Клиент просит скидку или промокод — решает менеджер",
  rule_57: "Оптовый запрос о деталях, документах, ценах или условиях поставки — решает менеджер",
  rule_60: "Резкое обращение, угроза спора или повторные сообщения без ответа — нужен менеджер",
  script_not_approved: "Общая редакция скрипта ещё не утверждена",
  wazzup_stub: "Заглушка Wazzup: сообщение клиента не дошло до ERP. Проверьте его в Wazzup",
  photo_only: "Клиент прислал изображение без пояснения",
  block_too_long: "Блок сообщений превышает допустимый объём",
  invalid_classification: "Не удалось определить вопрос после повторной классификации",
  invalid_generated_reply: "Черновик не прошёл проверку фактов и формата",
  missing_fact_slot: "В ответе отсутствует место для подтверждённого значения",
  unfilled_or_forbidden: "Остались незаполненные поля или запрещённая формулировка",
  situation_rules: "Подошло слишком много правил или между ними есть противоречие",
  delay_complaint: "Клиент жалуется на задержку заказа",
  product_page_price: "Цена на странице товара требует проверки",
  catalog_unavailable: "Не удалось получить подтверждение от каталога",
  catalog_incomplete: "Цена или результат проверки магазинов Mobis не получены",
  missing_price: "Нет подтверждённой цены",
  stock_unconfirmed: "Наличие у поставщика не подтверждено",
  part_not_found: "Каталог не нашёл деталь по этому номеру",
  mixed_catalog_results: "Детали в запросе требуют разных ответов поставщиков",
  unit_supply_check: "Двигатель или коробка SsangYong, Renault, GM: проверьте, можем ли поставить",
  unit_wholesale: "Двигатель или коробка: оптовый или контейнерный запрос",
  declined: "Клиент отказался от заказа: ответ на усмотрение менеджера",
  price_objection: "Клиент считает цену высокой: решает менеджер",
  photo_order: "Клиент просит фото детали. Проверьте, поступила ли она по заказу",
  korean_equipment: "Запрос по корейской спецтехнике требует проверки менеджера",
  vin_lookup: "Подберите номер детали по VIN",
  unit_mixed: "В запросе двигатель или коробка и другие детали",
  tracking_disabled: "Показ трек-номера по данным 1С выключен",
  missing_order: "Принадлежность заказа клиенту не подтверждена",
  missing_tracking: "У подтверждённого заказа нет трек-номера",
  ambiguous_order: "В 1С несколько возможных совпадений по заказу",
  order_needs_manager: "Заказ требует решения менеджера",
  order_status_unknown: "Нет данных о приёмке заказа в 1С",
  order_delayed: "Заказ в работе дольше обычного срока",
  onec_stale: "Данные заказа в 1С устарели",
  onec_unavailable: "Данные 1С недоступны",
  card_unavailable: "Нет действующей редакции шаблона",
  card_requires_review: "Шаблон требует проверки менеджером",
  condition_T29: "Для этого шаблона нужны фото с пояснением и отсутствие VIN и артикула",
  condition_T32: "В диалоге уже есть VIN, артикул или часть номера",
  condition_T35: "Шаблон подходит для неполного номера, когда нет VIN или полного артикула",
  condition_T36: "VIN уже указан в диалоге",
  condition_T14: "В сообщении нет номера заказа",
  condition_T56: "Нужен вопрос о совместимости б/у детали korean.parts со ссылкой на товар или названием сайта",
  condition_T58: "Клиент уже указал ссылку или название сайта",
  condition_T57: "Шаблон относится к запросу сертификата происхождения для розничного заказа",
  condition_T54: "Точную стоимость доставки должен проверить менеджер",
  condition_T53: "Ссылку на отзыв уже отправляли",
  condition_not_met: "Условия применения шаблона не выполнены",
  too_many_templates: "Подошло больше трёх шаблонов",
  translation_values: "Перевод изменил значения",
  invoice_request: "Клиент просит счёт. Выставьте счёт и отправьте быстрый ответ T74",
  waiting_reply: "Клиент ждёт ответа на предыдущее сообщение",
  checking_catalog: "Проверяются данные поставщиков",
  invalid_structured_output: "Модель вернула ответ в неверном формате",
  provider_unavailable: "Сервис модели недоступен",
  incomplete_response: "Модель вернула неполный ответ",
  length: "Проверьте длину ответа",
  language: "Проверьте язык ответа",
  forbidden_phrase: "Обнаружена запрещённая фраза",
  exact_date: "Указана точная дата",
  no_source_facts: "Для части вопроса нет подтверждённых данных",
  shipping_not_configured: "Условия доставки ещё не настроены",
  human_required: "Требуется менеджер",
  unconfirmed_catalog_price: "Цена детали не подтверждена каталогом",
  price_not_configured: "Коэффициент цены не задан",
  unknown_price: "Не задан тариф модели",
  monthly_budget: "Достигнут месячный лимит",
  new_message: "Пришло новое сообщение",
  manual_reply: "Сотрудник уже ответил",
  message_changed: "Входящее изменилось",
  timeout: "Превышено время ожидания",
  interrupted: "Задание прервано",
  greeting_name_mismatch: "Обращение по чужому имени убрано; проверьте ответ",
  manager_translation_failed: "Перевод для менеджера недоступен",
  generation_failed: "Не удалось подготовить ответ",
  policy_or_message_changed: "Условия отправки изменились",
};
const facts: Record<string,string> = {price:"цена",supplier_availability:"наличие у поставщика",warehouse_stock:"наличие на складе",order_status:"статус заказа",tracking:"трек-номер",order_amount:"сумма заказа",shipping_cost:"стоимость доставки",date:"дата",compatibility:"совместимость"};
function reasonLabel(code: string): string {
  if (reasons[code]) return reasons[code];
  if (code.startsWith("missing_")) return "Нет подтверждения — " + code.slice(8).split(",").map(key=>facts[key] || "сведения по запросу").join(", ");
  if (code.startsWith("provider_http_")) return "Сервис модели отклонил запрос";
  return "Черновик требует проверки менеджера";
}
type Draft = {
  id: string;
  state: string;
  decision: string;
  intent: string;
  language: string;
  client_language?: string;
  client_text?: string;
  body: string;
  final_text: string;
  manager_text: string | null;
  manager_language: string;
  reason: string;
  policy: { catalog_deadline?: number; kind?: string; passed?: boolean; reasons?: string[]; manager_note?: string; price_notes?: string[]; uncovered?: string;
    missing_facts?: string[]; not_found_numbers?: string[]; catalog_error_numbers?: string[];
    suggestions?: string[]; options?: {code:string;text:string}[]; translation_comparison?: {source:string;translation:string};
    basis?: {script_version:number|null;templates:Record<string,number>;rules:Record<string,number>;examples:string[];
      order_status?: {number:string; status:string; received:number | null; total:number; checked_at:string};
      facts:{source:string;kind:string;value:string|boolean|number;checked_at:string;number:string}[];
      combined_codes?:string[];template_titles?:Record<string,string>;removed:Record<string,string>;photo:boolean} };
  catalog_stale?: boolean;
  auto_at: string | null;
  created_at: string;

};
function refresh(query: ReturnType<typeof useQueryClient>) {
  for (const key of [
    "ai-draft",
    "ai-report",
    "conversations",
    "conversation",
    "messages",
    "notifications",
  ])
    void query.invalidateQueries({ queryKey: [key] });
}

function factLabel(kind:string) {
  const labels:Record<string,string>={site_usd:"Цена сайта, USD",site_url:"Ссылка на товар",chosen_usd:"Цена ответа, USD",extra_markup_krw:"Учтённая доп. наценка, ₩",usd:"Цена USD",name:"Название",available:"Есть у поставщика",found:"Номер в общем каталоге",year:"Год начала выпуска",tracking:"Трек-номер",status:"Результат",price_status:"Проверка цены",stores_status:"Проверка магазинов"};
  return labels[kind] || kind;
}

export function DraftPanel({
  conversationId,
  canWrite,
  managerLanguage,
  clientLanguage,
  translateOutgoing,
  onEdit,
}: {
  conversationId: string;
  canWrite: boolean;
  isAdmin?: boolean;
  managerLanguage: string;
  clientLanguage?: string;
  translateOutgoing: boolean;
  onEdit: (
    id: string,
    text: string,
    source: string,
    target: string | null,
    optionCode?: string,
  ) => void;
}) {
  const { t } = useTranslation("v1");
  const query = useQueryClient();
  const data = useQuery({
    queryKey: ["ai-draft", conversationId],
    queryFn: () =>
      api<{ item: Draft | null; configured: boolean; enabled: boolean; script_approved: boolean }>(
        "/api/conversations/" + conversationId + "/draft",
      ),
    refetchInterval: 4000,
  });
  const [opened, setOpened] = useState(false),
    [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  const [rejecting, setRejecting] = useState(false),
    [category, setCategory] = useState<string | null>(null),
    [reason, setReason] = useState("");
  const [sendLanguage, setSendLanguage] = useState<string | null>(null),
    [clientExpanded, setClientExpanded] = useState(false);
  const panelRef = useRef<HTMLElement>(null);
  const languageMenu = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const outside = (event: PointerEvent) => {
      if (
        event.target instanceof Node &&
        !panelRef.current?.contains(event.target) &&
        !languageMenu.current?.contains(event.target)
      )
        setOpened(false);
    };
    const key = (event: KeyboardEvent) => {
      if (event.altKey && event.code === "KeyA") {
        event.preventDefault();
        setOpened((value) => !value);
      } else if (event.key === "Escape" && !languageMenu.current) setOpened(false);
    };
    document.addEventListener("pointerdown", outside);
    window.addEventListener("keydown", key);
    return () => {
      document.removeEventListener("pointerdown", outside);
      window.removeEventListener("keydown", key);
    };
  }, []);
  const d = data.data?.item,
    pending = d?.decision === "pending";
  const order = d?.policy.basis?.order_status;
  const readable = !!d?.manager_text && d.manager_language === managerLanguage;
  useEffect(() => { if (!translateOutgoing) setSendLanguage(null); }, [translateOutgoing]);
  const target =
    sendLanguage === "original"
      ? managerLanguage
      : sendLanguage === "client" ? clientLanguage || "en" : sendLanguage || (translateOutgoing ? clientLanguage || d?.language || "" : managerLanguage);
  const state = data.isLoading
    ? "Загрузка…"
    : !pending
      ? "Черновика нет"
      : states[d.state] || d.state;
  const warnings = [
    ...new Set(
      [...(d?.policy.reasons || []), d?.reason || ""]
        .filter(value => value && !(value === "wazzup_stub" && d?.policy.manager_note))
        .map((value) => reasonLabel(value))
        .filter((label) => !d?.policy.manager_note?.split("\n").includes(label)),
    ),
  ];
  async function act(path: string, body?: unknown) {
    setBusy(true);
    setError("");
    try {
      await api(path, "POST", body);
      refresh(query);
      if (/\/(send|send-edited|reject)$/.test(path)) {
        setOpened(false);
        setSendLanguage(null);
      }
      return true;
    } catch (error) {
      setError(fail(error));
      return false;
    } finally {
      setBusy(false);
    }
  }
  const regenerate = () =>
    void act("/api/conversations/" + conversationId + "/draft/regenerate");
  return (
    <section
      ref={panelRef}
      className="ai-draft ai-draft-compact"
      aria-label="AI-черновик"
    >
      <button
        className="ai-draft-toggle"
        type="button"
        aria-expanded={opened}
        aria-controls={"ai-panel-" + conversationId}
        title="AI-помощник · Alt+A"
        onClick={() => setOpened(!opened)}
      >
        <b>AI-помощник</b>
        <span className={"ai-line-state " + (pending ? d.state : "empty")}>
          {state}
        </span>
        <span className="ai-line-preview" dir="auto">
          {pending && readable ? d.manager_text : ""}
        </span>
        {!pending && canWrite && data.data?.configured && data.data.enabled && (
          <span className="ai-prepare-hint">Подготовить</span>
        )}
      </button>
      {opened && (
        <div
          id={"ai-panel-" + conversationId}
          className="ai-draft-panel"
          role="region"
          aria-label="Панель AI-помощника"
        >
          <div className="ai-heading">
            <b>AI-помощник</b>
            <Badge variant="light">{state}</Badge>
            {d && (
              <small>
                {intents[d.intent]} · {languageName(d.language || "en")}
              </small>
            )}
          </div>
          {(error || data.error) && (
            <Alert color="red">{error || fail(data.error)}</Alert>
          )}
          {d?.auto_at && pending && (
            <Alert color="orange">
              Автоответ ожидает отправки. «Изменить» останавливает
              автоматическую отправку.
            </Alert>
          )}
          {data.data?.script_approved === false && !warnings.includes(reasonLabel("script_not_approved")) && <p>{reasonLabel("script_not_approved")}</p>}
          {pending && d?.state === "off" && d.reason !== "empty_customer_block" && <p>Клиент ничего не спросил. Чтобы ответить, нажмите «Подготовить».</p>}
          {pending && !d?.body && warnings.map(label => <p key={label}>{label}</p>)}
          {pending && !!d?.policy.missing_facts?.length && <Alert color="orange">
            Не хватает: {d.policy.missing_facts.map(k => facts[k] || k).join(", ")}
          </Alert>}
          {d?.body && pending && (
            <>
              {warnings.map((label) => (
                <small className="ai-warning" key={label}>
                  {label}
                </small>
              ))}
              {readable ? (
                <div className="ai-draft-body" dir="auto">
                  {d.manager_text}
                </div>
              ) : (
                <Alert color="orange">
                  Не удалось получить версию на вашем языке. Черновик не
                  отправлен.{" "}
                  <Button
                    size="xs"
                    variant="subtle"
                    disabled={busy}
                    onClick={() =>
                      void act("/api/drafts/" + d.id + "/reading/retry")
                    }
                  >
                    Повторить перевод
                  </Button>
                </Alert>
              )}
              {d.policy.kind === "template" && d.language === "en" && d.language !== managerLanguage && (
                <div className="ai-client-version"><b>Английский эталон</b><p dir="auto" style={{whiteSpace:"pre-wrap"}}>{d.body}</p></div>
              )}
              {d.policy.kind === "template" && d.client_text && d.client_language && d.client_language !== "en" && d.client_language !== managerLanguage && (
                <div className="ai-client-version"><b>Клиенту · {languageName(d.client_language)}</b><p dir="auto" style={{whiteSpace:"pre-wrap"}}>{d.client_text}</p></div>
              )}
              {d.policy.kind !== "template" && d.language !== managerLanguage && (
                <div className="ai-client-version">
                  <button
                    type="button"
                    aria-expanded={clientExpanded}
                    onClick={() => setClientExpanded(!clientExpanded)}
                  >
                    {d.language === (clientLanguage || d.client_language) ? "Клиенту" : "Оригинал"} · {languageName(d.language)}{" "}
                    {clientExpanded ? "▴" : "▾"}
                  </button>
                  <p dir="auto" className={clientExpanded ? "" : "is-clamped"}>
                    {d.body}
                  </p>
                </div>
              )}
            </>
          )}
          {canWrite &&
            d &&
            pending &&
            ["ready", "escalated"].includes(d.state) && (
              <div className="ai-actions">
                <div className="crm-send-group">
                  <Button
                    size="xs"
                    loading={busy}
                    disabled={(!readable && d.policy.kind !== "template") || !target}
                    title={"Отправить · " + languageName(target || "en")}
                    onClick={() =>
                      void act("/api/drafts/" + d.id + "/send", {
                        source_language: managerLanguage,
                        target_language: sendLanguage || target,
                      })
                    }
                  >
                    Отправить · {languageName(target || "en")}
                  </Button>
                  <SendLanguageMenu
                    value={sendLanguage}
                    onChange={setSendLanguage}
                    managerLanguage={managerLanguage}
                    clientLanguage={clientLanguage || d.client_language || "en"}
                    defaultLanguage={translateOutgoing ? (clientLanguage && clientLanguage !== "auto" ? clientLanguage : d.client_language || d.language) : managerLanguage}
                    dropdownRef={languageMenu}
                    disabled={busy}
                  />
                </div>
                <Button
                  size="xs"
                  variant="light"
                  disabled={busy || !readable}
                  onClick={async () => {
                    if (await act("/api/drafts/" + d.id + "/pause")) {
                      onEdit(
                        d.id,
                        d.manager_text!,
                        d.manager_language,
                        sendLanguage,
                      );
                      setOpened(false);
                    }
                  }}
                >
                  Изменить
                </Button>
                <Popover
                  opened={rejecting}
                  onChange={setRejecting}
                  withinPortal={false}
                  position="top"
                  width={260}
                >
                  <Popover.Target>
                    <Button
                      size="xs"
                      variant="subtle"
                      color="gray"
                      disabled={busy}
                      onClick={async () => {
                        if (await act("/api/drafts/" + d.id + "/pause"))
                          setRejecting(!rejecting);
                      }}
                    >
                      Отклонить
                    </Button>
                  </Popover.Target>
                  <Popover.Dropdown>
                    <Select
                      comboboxProps={{ withinPortal: false }}
                      label={t("rejectReason")}
                      value={category}
                      onChange={setCategory}
                      data={["incorrect", "irrelevant", "tone", "other"].map(
                        (value) => ({ value, label: t(value) }),
                      )}
                    />
                    <TextInput
                      mt="xs"
                      label={t("comment")}
                      value={reason}
                      onChange={(event) => setReason(event.currentTarget.value)}
                      maxLength={1000}
                    />
                    <Button
                      mt="xs"
                      size="xs"
                      loading={busy}
                      disabled={
                        !category || (category === "other" && !reason.trim())
                      }
                      onClick={async () => {
                        if (
                          await act("/api/drafts/" + d.id + "/reject", {
                            category,
                            reason,
                          })
                        ) {
                          setRejecting(false);
                          setReason("");
                        }
                      }}
                    >
                      Отклонить
                    </Button>
                  </Popover.Dropdown>
                </Popover>
                <Button
                  size="xs"
                  variant="subtle"
                  title="Подготовить заново"
                  disabled={busy}
                  onClick={regenerate}
                >
                  Заново
                </Button>
              </div>
            )}
          {pending && d?.reason === "checking_catalog" && d.policy.catalog_deadline && <p>
            Проверяется каталог. Если он не ответит до {new Date(d.policy.catalog_deadline * 1000).toLocaleTimeString("ru-RU", {hour: "2-digit", minute: "2-digit"})}, цену и наличие нужно будет проверить вручную
          </p>}
          {d?.policy.manager_note && <Alert color="blue" style={{whiteSpace:"pre-line"}}>{d.policy.manager_note}</Alert>}
          {d?.policy.price_notes?.map(note => <Alert key={note} color="orange">{note}</Alert>)}
          {d?.policy.suggestions?.length ? <p>Подсказки: {d.policy.suggestions.map(code => [code,d.policy.basis?.template_titles?.[code]].filter(Boolean).join(" · ")).join(", ")}</p> : null}
          {d?.policy.options?.map(option => <div key={option.code}>
            <b>{[option.code,d.policy.basis?.template_titles?.[option.code]].filter(Boolean).join(" · ")}</b><p style={{whiteSpace:"pre-wrap"}}>{option.text}</p>
            {canWrite && pending && <Button size="xs" onClick={async()=>{if(await act("/api/drafts/"+d.id+"/pause")){onEdit(d.id,option.text,"en",sendLanguage,option.code);setOpened(false)}}}>Выбрать</Button>}
          </div>)}
          {d?.policy.basis?.combined_codes && d.policy.basis.combined_codes.length > 1 && d.body && (
            <p>Ответ собран из шаблонов: {d.policy.basis.combined_codes.map(code =>
              [code, d.policy.basis?.template_titles?.[code]].filter(Boolean).join(" · ")
            ).join(", ")}</p>
          )}
          {d?.policy.uncovered && <p>Без ответа осталось: {d.policy.uncovered}</p>}
          {d?.policy.translation_comparison && <div><p>{d.policy.translation_comparison.source}</p><p>{d.policy.translation_comparison.translation}</p></div>}
          {d?.catalog_stale && <div>Проверка каталога устарела. <Button size="xs" onClick={regenerate} disabled={busy}>Проверить заново</Button></div>}
          {d?.policy.basis && <details>
            <summary>На чём основан ответ</summary>
            {order && <p>
              Заказ №{order.number} · {order.status} · {order.received === null ? "Нет данных о приёмке" : <>Принято позиций {order.received} из {order.total}</>}
              <br />Проверено в 1С <time dateTime={order.checked_at}>
                {new Date(order.checked_at).toLocaleString("ru-RU", {
                  timeZone: "Asia/Seoul", dateStyle: "short", timeStyle: "short",
                })}
              </time> по Сеулу
            </p>}
            {d.policy.basis.photo && <p>Клиент прислал фото</p>}
            <p>Редакция скрипта {d.policy.basis.script_version ?? "не утверждена"}</p>
            {Object.entries({...d.policy.basis.rules,...d.policy.basis.templates}).map(([code,version])=><p key={code}>{code} · ред. {version}</p>)}
            <p>Примеров {d.policy.basis.examples.length}</p>
            {d.policy.basis.facts.map((f,i)=><p key={i}>{f.number} · {f.source} · {factLabel(f.kind)} · {typeof f.value==="boolean"?(f.value?"да":"нет"):String(f.value)} · {new Date(f.checked_at).toLocaleString()}</p>)}
            {Object.entries(d.policy.basis.removed).map(([code,reason])=><p key={code}>{code} · {d.policy.basis?.template_titles?.[code]} · {reasonLabel(reason)}</p>)}
          </details>}
          {canWrite &&
            data.data?.configured &&
            data.data.enabled &&
            (!pending || !d?.body) && (
              <Button
                size="xs"
                variant="subtle"
                disabled={
                  busy || (pending && (d.state === "generating" || d.state === "queued"))
                }
                onClick={regenerate}
              >
                Подготовить
              </Button>
            )}
        </div>
      )}
    </section>
  );
}

type Mode = "off" | "draft" | "auto";
type Config = MarketConfig & {
  enabled: boolean;
  model: string;
  classifier: string;
  embedding_model: string;
  translation_model:string;
  summary_model:string;
  tracking_enabled:boolean;
  confirm_draft_value_changes:boolean;
  confirm_service_text:boolean;
  fedex_tracking_link:string;
  ems_tracking_link:string;
  auto_prepare_email:boolean;
  use_higher_site_price:boolean;
  auto_prepare_thanks:boolean;
  combine_templates:boolean;
  catalog_year_limit:number;
  catalog_price_limit:number;
  catalog_wait_minutes:number;
  catalog_ttl_hours:number;
  monthly_limit: number;
  timezone: string;
  hours: Record<string, string[]>;
  holidays: string[];
  modes: Record<string, Mode[]>;
  greeting_auto: boolean;
  delay_min: number;
  delay_max: number;
  daily_limit: number;
  coefficient: number | null;
  rounding: string;
  keywords: string[];
  human_tags: string[];
  duty_user_id: string | null;
  style: string;
  forbidden: string[];
  signature: string;
  policies: Record<string, string>;
  rates: Record<string, number[]>;
};
type ConfigResult = {
  config: Config;
  version: string;
  configured: boolean;
  month_cost: number;
};
export function AISettings({ keyControl }: { keyControl: ReactNode }) {
  const data = useQuery({
    queryKey: ["ai-settings"],
    queryFn: () => api<ConfigResult>("/api/ai/settings"),
  });
  if (data.error) return <Alert color="red">{fail(data.error)}</Alert>;
  return (
    <section className="surface settings-card">
      <h3>AI · черновики и автоответы</h3>
      <p className="muted">
        По умолчанию ответы проверяет менеджер. Помощник ищет цену детали в Mobis,
        затем при необходимости в Renault. Формула задаётся в разделе «Ценообразование».
      </p>
      {keyControl}
      {data.data ? (
        <ConfigForm key={data.data.version} initial={data.data} />
      ) : (
        <Loader />
      )}

    </section>
  );
}
function ConfigForm({ initial }: { initial: ConfigResult }) {
  const query = useQueryClient();
  const [c, set] = useState(initial.config),
    [busy, setBusy] = useState(""),
    [feedback, setFeedback] = useState("");
  const team = useQuery({
    queryKey: ["team"],
    queryFn: () =>
      api<Member[]>("/api/team"),
  });
  const change = <K extends keyof Config>(key: K, value: Config[K]) =>
    set((x) => ({ ...x, [key]: value }));
  const marketIssue = marketError(c);
  async function save() {
    if (marketIssue || !confirmOrderStatuses(initial.config, c)) return;
    setBusy("save");
    setFeedback("");
    try {
      await api("/api/ai/settings", "PUT", {
        config: c,
        version: initial.version,
      });
      await query.invalidateQueries({ queryKey: ["ai-settings"] });
      setFeedback("Сохранено");
    } catch (e) {
      setFeedback(fail(e));
    } finally {
      setBusy("");
    }
  }
  async function check() {
    setBusy("check");
    setFeedback("");
    try {
      await api("/api/ai/check", "POST");
      setFeedback("Модели и эмбеддинги доступны");
    } catch (e) {
      setFeedback(fail(e));
    } finally {
      setBusy("");
    }
  }
  return (
    <div className="ai-config">
      <Checkbox
        label="Готовить AI-черновики для новых входящих"
        checked={c.enabled}
        onChange={(e) => change("enabled", e.currentTarget.checked)}
      />
      <div className="ai-grid">
        {(["model", "classifier", "embedding_model","translation_model","summary_model"] as const).map((key, i) => (
          <TextInput
            key={key}
            label={
              [
                "Основная модель",
                "Модель классификатора",
                "Модель эмбеддингов","Модель перевода","Модель сводки",
              ][i]
            }
            value={c[key]}
            onChange={(e) => change(key, e.currentTarget.value)}
          />
        ))}
        <NumberInput
          label="Месячный лимит AI, USD"
          description="Общий лимит для всех платных операций"
          value={c.monthly_limit}
          min={0}
          onChange={(v) => change("monthly_limit", Number(v))}
        />
        <TextInput
          label="Часовой пояс"
          value={c.timezone}
          onChange={(e) => change("timezone", e.currentTarget.value)}
        />
        <Select
          label="Дежурный менеджер"
          clearable
          value={c.duty_user_id}
          data={memberOptions(team.data?.filter((u) => u.role !== "staff"))}
          onChange={(v) => change("duty_user_id", v)}
        />
      </div>
      <p>
        Расход в этом месяце: ${initial.month_cost.toFixed(4)} ·{" "}
        {initial.configured ? "Ключ задан" : "Ключ не задан"}
      </p>
      <div className="ai-table">
        <Table>
          <Table.Thead>
            <Table.Tr>
              <Table.Th>Тип вопроса</Table.Th>
              <Table.Th>В рабочее время</Table.Th>
              <Table.Th>Вне рабочего времени</Table.Th>
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            {Object.entries(intents).map(([key, label]) => (
              <Table.Tr key={key}>
                <Table.Td>{label}</Table.Td>
                {[0, 1].map((index) => (
                  <Table.Td key={index}>
                    <Select
                      aria-label={
                        label +
                        (index ? " вне рабочего времени" : " в рабочее время")
                      }
                      value={c.modes[key][index]}
                      data={[
                        { value: "off", label: "Выключено" },
                        { value: "draft", label: "Черновик" },
                        ...(["payment", "return_complaint"].includes(key)
                          ? []
                          : [{ value: "auto", label: "Автоответ" }]),
                      ]}
                      onChange={(v) => {
                        if (
                          v === "auto" &&
                          !window.confirm(
                            "Разрешить автоматические ответы этого типа после проверки правил?",
                          )
                        )
                          return;
                        const modes = { ...c.modes, [key]: [...c.modes[key]] };
                        modes[key][index] = (v || "draft") as Mode;
                        change("modes", modes);
                      }}
                    />
                  </Table.Td>
                ))}
              </Table.Tr>
            ))}
          </Table.Tbody>
        </Table>
      </div>
      <Checkbox
        label="Разрешить автоответ на приветствие"
        checked={c.greeting_auto}
        onChange={(e) => change("greeting_auto", e.currentTarget.checked)}
      />
      <div className="ai-grid">
        <NumberInput
          label="Минимальная пауза, секунд"
          value={c.delay_min}
          min={5}
          max={120}
          onChange={(v) => change("delay_min", Number(v))}
        />
        <NumberInput
          label="Максимальная пауза, секунд"
          value={c.delay_max}
          min={c.delay_min}
          max={120}
          onChange={(v) => change("delay_max", Number(v))}
        />
        <NumberInput
          label="Автоответов на диалог в сутки"
          value={c.daily_limit}
          min={0}
          max={30}
          onChange={(v) => change("daily_limit", Number(v))}
        />
      </div>
      <details>
        <summary>Рабочее время и праздники</summary>
        <div className="ai-grid">
          {["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"].map((label, i) => (
            <TextInput
              key={label}
              label={label}
              description="Например: 09:00-13:00, 14:00-18:00. Пусто — выходной"
              value={(c.hours[String(i + 1)] || []).join(", ")}
              onChange={(e) =>
                change("hours", {
                  ...c.hours,
                  [String(i + 1)]: e.currentTarget.value
                    .split(",")
                    .map((s) => s.trim())
                    .filter(Boolean),
                })
              }
            />
          ))}
        </div>
        <TagsInput
          label="Праздники, ГГГГ-ММ-ДД"
          value={c.holidays}
          onChange={(v) => change("holidays", v)}
        />
      </details>
      <details>
        <summary>Передача диалога менеджеру</summary>
        <TagsInput
          label="Ключевые фразы для передачи менеджеру"
          value={c.keywords}
          onChange={(v) => change("keywords", v)}
        />
        <TagsInput
          label="Теги клиентов: всегда менеджеру"
          value={c.human_tags}
          onChange={(v) => change("human_tags", v)}
        />
      </details>
      <details>
        <summary>Факты и проверка ответа</summary>
        <Checkbox label="Готовить черновики для писем" checked={c.auto_prepare_email}
          onChange={(e)=>change("auto_prepare_email",e.currentTarget.checked)}/>
        <Checkbox label="Собирать один ответ из нескольких шаблонов" checked={c.combine_templates}
          onChange={(e)=>change("combine_templates",e.currentTarget.checked)}/>
        <Checkbox label="Готовить ответ на благодарность сразу, без кнопки" checked={c.auto_prepare_thanks}
          onChange={(e)=>change("auto_prepare_thanks",e.currentTarget.checked)}/>
        <Checkbox label="Спрашивать, если менеджер изменил числа черновика" checked={c.confirm_draft_value_changes}
          onChange={(e)=>change("confirm_draft_value_changes",e.currentTarget.checked)}/>
        <Checkbox label="Спрашивать, если в тексте клиенту русские слова или служебная разметка"
          checked={c.confirm_service_text} onChange={(e)=>change("confirm_service_text",e.currentTarget.checked)}/>
        <Checkbox label="Предлагать T19 по трек-номеру подтверждённого заказа" checked={c.tracking_enabled} onChange={(e)=>change("tracking_enabled",e.currentTarget.checked)}/>
        <TextInput label="Ссылка на отслеживание FedEx" description="Для трек-номера укажите {номер}"
          value={c.fedex_tracking_link} onChange={e=>change("fedex_tracking_link",e.currentTarget.value)}/>
        <TextInput label="Ссылка на отслеживание EMS" description="Для трек-номера укажите {номер}"
          value={c.ems_tracking_link} onChange={e=>change("ems_tracking_link",e.currentTarget.value)}/>
        <Checkbox label="При расхождении с сайтом ставить в ответ большую цену" checked={c.use_higher_site_price}
          onChange={(e)=>change("use_higher_site_price",e.currentTarget.checked)}/>
        <NumberInput label="Порог T34 по году начала выпуска" value={c.catalog_year_limit} min={1900} max={2100} onChange={v=>change("catalog_year_limit",Number(v))}/>
        <NumberInput label="Ждать каталог не дольше, минут" value={c.catalog_wait_minutes} min={1} max={1440} allowDecimal={false} onChange={v=>change("catalog_wait_minutes",Number(v))}/>
        <NumberInput label="Порог T34 по цене, USD" value={c.catalog_price_limit} min={0.01} onChange={v=>change("catalog_price_limit",Number(v))}/>
        <NumberInput label="Срок годности проверки каталога, часы" value={c.catalog_ttl_hours} min={1} max={720} onChange={v=>change("catalog_ttl_hours",Number(v))}/>
        <TagsInput label="Запрещённые фразы и обещания" value={c.forbidden} onChange={v=>change("forbidden",v)}/>
      </details>
      <MarketSettings config={c} change={(key, value) => set(x => ({ ...x, [key]: value }))} />
      <details>
        <summary>Тарифы моделей для учёта расходов</summary>
        <p className="muted">
          USD за миллион токенов. При смене модели укажите её тариф. Расчёт без
          скидки за кэш, счёт провайдера может отличаться.
        </p>
        {[...new Set([c.model, c.classifier, c.embedding_model,c.translation_model,c.summary_model])].map(
          (model) => (
            <div className="ai-grid" key={model}>
              <b>{model}</b>
              {[0, 1].map((index) => (
                <NumberInput
                  key={index}
                  label={index ? "Выходящие токены" : "Входящие токены"}
                  min={0}
                  value={c.rates[model]?.[index] ?? ""}
                  onChange={(v) => {
                    const rates = {
                      ...c.rates,
                      [model]: [...(c.rates[model] || [0, 0])],
                    };
                    rates[model][index] = Number(v);
                    change("rates", rates);
                  }}
                />
              ))}
            </div>
          ),
        )}
      </details>
      {feedback && <Alert>{feedback}</Alert>}
      {marketIssue && <Alert color="red" title="Рынки и агрегаты">{marketIssue}</Alert>}
      <div className="ai-actions">
        <Button
          loading={busy === "save"}
          disabled={!!busy || !!marketIssue}
          onClick={() => void save()}
        >
          Сохранить правила AI
        </Button>
        <Button
          variant="default"
          loading={busy === "check"}
          disabled={!!busy}
          onClick={() => void check()}
        >
          Проверить OpenAI
        </Button>
      </div>
    </div>
  );
}
export function AIReport() {
  const data = useQuery({
    queryKey: ["ai-report"],
    queryFn: () =>
      api<{
        month_cost: number;
        groups: {
          week: string;
          intent: string;
          decision: string;
          state: string;
          count: number;
        }[];
        recent: Draft[];
        usage: {
          model: string;
          tokens_in: number;
          tokens_out: number;
          cost_usd: number;
          error: string | null;
          created_at: string;
        }[];
      }>("/api/reports/ai"),
    refetchInterval: 15000,
  });
  if (data.error) return <Alert color="red">{fail(data.error)}</Alert>;
  if (!data.data) return <Loader />;
  const totals = new Map<string, number>();
  for (const g of data.data.groups)
    totals.set(
      g.week + g.intent,
      (totals.get(g.week + g.intent) || 0) + g.count,
    );
  return (
    <div className="ai-report">
      <section className="surface settings-card">
        <h3>AI за последние 30 дней</h3>
        <p>Расход за текущий месяц: ${data.data.month_cost.toFixed(4)}</p>
        <div className="ai-table">
          <Table>
            <Table.Thead>
              <Table.Tr>
                {[
                  "Неделя",
                  "Тип вопроса",
                  "Состояние",
                  "Решение",
                  "Количество",
                  "Доля",
                ].map((x) => (
                  <Table.Th key={x}>{x}</Table.Th>
                ))}
              </Table.Tr>
            </Table.Thead>
            <Table.Tbody>
              {data.data.groups.map((g, i) => (
                <Table.Tr key={i}>
                  <Table.Td>{g.week.slice(0, 10)}</Table.Td>
                  <Table.Td>{intents[g.intent]}</Table.Td>
                  <Table.Td>{states[g.state] || g.state}</Table.Td>
                  <Table.Td>{decisions[g.decision] || g.decision}</Table.Td>
                  <Table.Td>{g.count}</Table.Td>
                  <Table.Td>
                    {Math.round(
                      (g.count / (totals.get(g.week + g.intent) || 1)) * 100,
                    )}
                    %
                  </Table.Td>
                </Table.Tr>
              ))}
            </Table.Tbody>
          </Table>
        </div>
        {!data.data.groups.length && <p>AI-обращений пока нет.</p>}
      </section>
      <section className="surface settings-card">
        <h3>Последние решения и причины</h3>
        {data.data.recent.map((d) => (
          <details key={d.id}>
            <summary>
              {intents[d.intent]} · {states[d.state]} · {decisions[d.decision]}
            </summary>
            <p>{reasonLabel(d.reason)}</p>
            <p dir="auto">{d.body}</p>
            {d.final_text && <p dir="auto">Итог: {d.final_text}</p>}
            <p>{d.policy.reasons?.map((r) => reasonLabel(r)).join("; ")}</p>
          </details>
        ))}
      </section>
      <section className="surface settings-card">
        <h3>Журнал запросов AI</h3>
        {data.data.usage.map((u, i) => (
          <p key={i}>
            {u.model} · {u.tokens_in} / {u.tokens_out} токенов · $
            {u.cost_usd.toFixed(6)} {u.error ? "· " + u.error : ""}
          </p>
        ))}
      </section>
    </div>
  );
}
