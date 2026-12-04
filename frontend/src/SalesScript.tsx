import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert,
  Button,
  Checkbox,
  Group,
  Select,
  Textarea,
  TextInput,
} from "@mantine/core";
import { api } from "./api";
import { TemplateAdmin } from "./ReplyTemplates";

type General = {
  effective_date: string;
  rules: { number: number; section: string; rule: string; source: string }[];
};
type Situation = {
  title: string;
  situation: string;
  answer: string;
  avoid: string;
  reason: string;
  scope: string;
  public_reason: boolean;
  condition: string;
  templates: string[];
  questions: string;
};
type Content = General | Situation;
type Edition = { code: string; version: number; content: Content };
type Registry = {
  active: Record<string, { version: number }>;
  revisions: Edition[];
  events: {
    id: number;
    code: string;
    version: number;
    action: string;
    created_at: string;
  }[];
};

const blank: Situation = {
  title: "",
  situation: "",
  answer: "",
  avoid: "",
  reason: "",
  scope: "",
  public_reason: false,
  condition: "",
  templates: [],
  questions: "",
};
const titles = {
  title: "Название",
  situation: "Ситуация",
  answer: "Как отвечать",
  avoid: "Чего не обещать",
  reason: "Причина",
  scope: "Где действует",
  questions: "Проверочные вопросы и ожидаемые исходы",
};

function Editor({
  edition,
  latest,
  onSaved,
}: {
  edition: Edition;
  latest: number;
  onSaved: (code: string) => void;
}) {
  const [document, setDocument] = useState<Content>(edition.content);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  async function save() {
    setBusy(true);
    try {
      await api("/api/ai/script/" + edition.code, "PUT", {
        content: document,
        previous_version: latest,
      });
      onSaved(edition.code);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <section>
      {error && <Alert color="red">{error}</Alert>}
      {"rules" in document ? (
        <>
          <TextInput
            type="date"
            label="Дата действия тарифов"
            value={document.effective_date}
            onChange={(e) =>
              setDocument({
                ...document,
                effective_date: e.currentTarget.value,
              })
            }
          />
          {document.rules.map((rule, i) => (
            <div key={rule.number}>
              <Textarea
                autosize
                label={rule.number + ". " + rule.section}
                value={rule.rule}
                onChange={(e) =>
                  setDocument({
                    ...document,
                    rules: document.rules.map((r, j) =>
                      i === j ? { ...r, rule: e.currentTarget.value } : r,
                    ),
                  })
                }
              />
              <small>{rule.source}</small>
            </div>
          ))}
        </>
      ) : (
        <>
          {(Object.keys(titles) as (keyof typeof titles)[]).map((k) => (
            <Textarea
              key={k}
              label={titles[k]}
              autosize
              value={document[k]}
              onChange={(e) =>
                setDocument({ ...document, [k]: e.currentTarget.value })
              }
            />
          ))}
          <Checkbox
            label="Причину можно называть клиенту"
            checked={document.public_reason}
            onChange={(e) =>
              setDocument({
                ...document,
                public_reason: e.currentTarget.checked,
              })
            }
          />
          <Select
            label="Условие для кода"
            value={document.condition}
            data={[
              { value: "", label: "Нет" },
              {
                value: "korean_product",
                label: "Карточка товара korean.parts или клиент назвал сайт",
              },
            ]}
            onChange={(v) => setDocument({ ...document, condition: v || "" })}
          />
          <TextInput
            label="Связанные шаблоны через запятую"
            defaultValue={document.templates.join(", ")}
            onChange={(e) =>
              setDocument({
                ...document,
                templates: e.currentTarget.value
                  .split(",")
                  .map((s) => s.trim())
                  .filter(Boolean),
              })
            }
          />
        </>
      )}
      <Button disabled={busy} onClick={save}>
        Сохранить черновик редакции
      </Button>
    </section>
  );
}

function Script() {
  const cache = useQueryClient();
  const registry = useQuery({
    queryKey: ["sales-script"],
    queryFn: () => api<Registry>("/api/ai/script"),
  });
  const [code, setCode] = useState("general");
  const [num, setNum] = useState<number | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const result = registry.data;
  if (!result) return <p>{registry.error?.message || "Загрузка…"}</p>;
  const versions = result.revisions.filter((r) => r.code === code);
  const selected = versions.find((r) => r.version === num) ||
    versions[0] || { code, version: 0, content: blank };
  const active = result.active[code]?.version;
  async function refresh(next: string) {
    await cache.invalidateQueries({ queryKey: ["sales-script"] });
    setCode(next);
    setNum(null);
  }
  async function change(action: string) {
    setBusy(true);
    try {
      const response = await api<{ code: string }>(
        `/api/ai/script/${code}/${selected.version}/${action}`,
        "POST",
        {},
      );
      await refresh(response.code);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  const opts = Array.from(new Set(result.revisions.map((r) => r.code)));
  return (
    <div>
      {error && <Alert color="red">{error}</Alert>}
      <Group>
        <Select
          label="Правило"
          value={code}
          data={[...new Set([...opts, code])].map((v) => ({
            value: v,
            label: v === "general" ? "Общие правила" : v,
          }))}
          onChange={(v) => {
            if (v) {
              setCode(v);
              setNum(null);
            }
          }}
        />
        <Button
          variant="light"
          onClick={() => {
            setCode("proposal-" + crypto.randomUUID());
            setNum(null);
          }}
        >
          Новое правило по ситуации
        </Button>
      </Group>
      <Group>
        <Select
          label="Редакция"
          value={String(selected.version)}
          data={versions.map((v) => ({
            value: String(v.version),
            label:
              String(v.version) + (active === v.version ? " · действует" : ""),
          }))}
          onChange={(v) => setNum(Number(v))}
        />
        {selected.version > 0 && active !== selected.version && (
          <Button disabled={busy} onClick={() => change("activate")}>
            {active && selected.version < active
              ? "Вернуть эту редакцию"
              : "Утвердить редакцию"}
          </Button>
        )}
        {active === selected.version && (
          <Button
            disabled={busy}
            variant="light"
            onClick={() => change("disable")}
          >
            Отключить
          </Button>
        )}
      </Group>
      <Editor
        key={code + "-" + selected.version}
        edition={selected}
        latest={versions[0]?.version || 0}
        onSaved={refresh}
      />
      <details>
        <summary>История включений и отключений</summary>
        {result.events
          .filter((e) => e.code === code)
          .map((e) => (
            <p key={e.id}>
              {new Date(e.created_at).toLocaleString()} · ред. {e.version} ·{" "}
              {e.action === "activate" ? "Включена" : "Отключена"}
            </p>
          ))}
      </details>
    </div>
  );
}

export function AssistantTraining() {
  const [tab, setTab] = useState("templates");
  return (
    <>
      <Group>
        <Button
          variant={tab === "templates" ? "filled" : "light"}
          onClick={() => setTab("templates")}
        >
          Шаблоны
        </Button>
        <Button
          variant={tab === "script" ? "filled" : "light"}
          onClick={() => setTab("script")}
        >
          Скрипт
        </Button>
      </Group>
      {tab === "templates" ? <TemplateAdmin /> : <Script />}
    </>
  );
}
