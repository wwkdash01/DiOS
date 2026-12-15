import "./operations.css";
import { t as translateUI } from "../../../lib/i18n";
import { useEffect, useState } from "react";
import type { Connector, ConnectorConfigProperty, ConnectorType } from "../../../types";
import { api } from "../../../api/os";
import Drawer from "../../../components/Drawer";

function defaultConfig(manifest: ConnectorType): Record<string, unknown> {
  const config: Record<string, unknown> = {};
  for (const [name, property] of Object.entries(manifest.config_schema.properties ?? {})) {
    if (property.default !== undefined) config[name] = property.default;
    else if (property.enum?.length) config[name] = property.enum[0];
    else if (property.type === "boolean") config[name] = false;
    else config[name] = "";
  }
  return config;
}

function needsConfiguration(manifest: ConnectorType, config: Record<string, unknown>): boolean {
  return (manifest.config_schema.required ?? []).some((name) => {
    const value = config[name];
    return value === undefined || value === null || value === "";
  });
}

function ConfigField({
  name,
  property,
  required,
  value,
  onChange,
}: {
  name: string;
  property: ConnectorConfigProperty;
  required: boolean;
  value: unknown;
  onChange: (value: unknown) => void;
}) {
  const label = `${property.title ?? name}${required ? " *" : ""}`;
  let control;

  if (property.enum?.length) {
    control = (
      <select value={String(value ?? "")} onChange={(event) => onChange(event.target.value)}>
        {property.enum.map((option) => (
          <option key={String(option)} value={String(option)}>{translateUI(String(option))}</option>
        ))}
      </select>
    );
  } else if (property.type === "boolean") {
    control = (
      <input
        type="checkbox"
        checked={Boolean(value)}
        onChange={(event) => onChange(event.target.checked)}
      />
    );
  } else if (property.type === "integer" || property.type === "number") {
    control = (
      <input
        type="number"
        value={typeof value === "number" ? value : ""}
        onChange={(event) => onChange(event.target.value === "" ? "" : Number(event.target.value))}
      />
    );
  } else {
    control = (
      <input
        type={property.writeOnly ? "password" : "text"}
        value={String(value ?? "")}
        onChange={(event) => onChange(event.target.value)}
      />
    );
  }

  return (
    <>
      <label>{translateUI(label)}</label>
      {translateUI(control)}
      {property.description && (
        <p className="text-muted" style={{ fontSize: 12 }}>{property.description}</p>
      )}
    </>
  );
}

export default function ConnectorsPage() {
  const [connectors, setConnectors] = useState<Connector[]>([]);
  const [connectorTypes, setConnectorTypes] = useState<ConnectorType[]>([]);
  const [filter, setFilter] = useState("");
  const [source, setSource] = useState("");
  const [editId, setEditId] = useState("");
  const [opening, setOpening] = useState(false);
  const [editType, setEditType] = useState<string | null>(null);
  const [localConfig, setLocalConfig] = useState<Record<string, unknown>>({});
  const [error, setError] = useState("");

  const load = async () => {
    try {
      const [instances, manifests] = await Promise.all([
        api.listConnectors(),
        api.listConnectorTypes(),
      ]);
      setConnectors(instances);
      setConnectorTypes(manifests);
      setError("");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Connector 加载失败");
    }
  };

  useEffect(() => {
    let active = true;
    Promise.all([api.listConnectors(), api.listConnectorTypes()])
      .then(([instances, manifests]) => {
        if (!active) return;
        setConnectors(instances);
        setConnectorTypes(manifests);
        setError("");
      })
      .catch((reason: unknown) => {
        if (active) setError(reason instanceof Error ? reason.message : "Connector 加载失败");
      });
    return () => { active = false; };
  }, []);

  const editManifest = connectorTypes.find((manifest) => manifest.type === editType);

  const openConfig = async (manifest: ConnectorType, id = "") => {
    if (opening) return;
    setOpening(true);
    let existing: Connector | undefined;
    try {
      if (id) {
        existing = await api.getConnector(id);
        if (existing.type !== manifest.type && !manifest.aliases.includes(existing.type)) throw new Error();
      }
    } catch {
      setError("连接器读取失败，请刷新。");
      return;
    } finally {setOpening(false);}
    setEditId(id);
    const defaults = defaultConfig(manifest);
    if (existing && manifest.aliases.includes(existing.type) && "platform" in defaults) {
      defaults.platform = existing.type;
    }
    setLocalConfig({ ...defaults, ...(existing?.config ?? {}) });
    setError("");
    setEditType(manifest.type);
  };

  const toggleEnabled = async (manifest: ConnectorType, existing?: Connector) => {
    const defaults = defaultConfig(manifest);
    if (!existing && needsConfiguration(manifest, defaults)) {
      openConfig(manifest);
      return;
    }
    try {
      if (existing) {
        await api.updateConnector(existing.id, { enabled: !existing.enabled });
      } else {
        await api.createConnector({
          type: manifest.type,
          name: manifest.label,
          enabled: true,
          config: defaults,
        });
      }
      await load();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Connector 更新失败");
    }
  };

  const saveConfig = async () => {
    if (!editManifest) return;
    try {
      if (editId) {
        await api.updateConnector(editId, { config: localConfig });
      } else {
        await api.createConnector({
          type: editManifest.type,
          name: editManifest.label,
          enabled: true,
          config: localConfig,
        });
      }
      setEditType(null);
      await load();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Connector 保存失败");
    }
  };

  async function remove(connector: Connector) {
    if (!window.confirm(translateUI("删除此连接器？已有订阅不会自动删除。"))) return;
    try { await api.deleteConnector(connector.id); await load(); }
    catch {setError("连接器删除未确认，请刷新。");}
  }

  const rows = connectorTypes.flatMap(manifest => {
    const instances = connectors.filter(item => item.type === manifest.type || manifest.aliases.includes(item.type));
    return (instances.length ? instances : [undefined]).map(connector => ({manifest, connector}));
  });

  const webhookSource = editManifest?.capabilities.includes("webhook")
    ? String(localConfig.platform || editManifest.type)
    : "";

  return (
    <div className="panel">
      <p className="text-muted" style={{ marginBottom: 12 }}>{translateUI("事件源负责将外部事件接入 DiOS，用于触发 Agent。类型和配置项由 Connector Manifest 提供。")}</p>

      {error && <p style={{ color: "var(--color-danger)", marginBottom: 12 }}>{translateUI(error)}</p>}

      <div className="ops-row">
        <select aria-label={translateUI("连接器类型")} value={filter} onChange={event => setFilter(event.target.value)}>
          <option value="">{translateUI("全部类型")}</option>
          {connectorTypes.map(item => <option key={item.type} value={item.type}>{item.label}</option>)}
        </select>
        <input placeholder={translateUI("按来源筛选")} value={source} onChange={event => setSource(event.target.value)} />
      </div>
      <div className="card-grid">
        {rows.filter(({manifest}) => (!filter || manifest.type === filter) && (!source.trim() ||
          manifest.accepted_source_patterns.some(pattern => pattern.toLowerCase().includes(source.trim().toLowerCase())))).map(({manifest, connector}) => {
          const enabled = connector?.enabled ?? false;
          return (
            <div key={connector?.id || manifest.type} className={`entity-card ${enabled ? "" : "connector-disabled"}`}>
              <div className="entity-card-header">
                <span className="entity-card-name">{translateUI(manifest.label)}</span>
                <label className="sub-toggle" onClick={(event) => event.stopPropagation()}>
                  <input
                    type="checkbox"
                    checked={enabled}
                    onChange={() => { void toggleEnabled(manifest,connector); }}
                  />
                  <span>{translateUI(enabled ? "已启用" : "未启用")}</span>
                </label>
              </div>
              {connector && <code>{connector.name} · {connector.id}</code>}
              <p className="entity-card-desc">{manifest.description}</p>
              <p className="entity-card-desc">{translateUI("支持的来源")} · {manifest.accepted_source_patterns.join(", ")}</p>
              <div className="entity-card-actions">
                {connector && <button className="btn-sm btn-danger" onClick={() => void remove(connector)}>{translateUI("删除")}</button>}
                <button className="btn-sm btn-secondary" disabled={opening} onClick={() => void openConfig(manifest,connector?.id)}>{translateUI("配置")}</button>
              </div>
            </div>
          );
        })}
      </div>

      <Drawer
        open={!!editManifest}
        title={translateUI(translateUI("配置 - {0}", [editManifest?.label ?? ""]))}
        onClose={() => setEditType(null)}
      >
        {editManifest && (
          <div className="drawer-form">
            {error && <p role="alert">{translateUI(error)}</p>}
            {Object.entries(editManifest.config_schema.properties ?? {}).map(([name, property]) => (
              <ConfigField
                key={name}
                name={name}
                property={editManifest.secret_fields.includes(name) ? {...property, writeOnly:true} : property}
                required={(editManifest.config_schema.required ?? []).includes(name)}
                value={localConfig[name]}
                onChange={(value) => setLocalConfig((current) => ({ ...current, [name]: value }))}
              />
            ))}

            {webhookSource && (
              <>
                <label>{translateUI("Webhook 路径")}</label>
                <input
                  readOnly
                  value={`/api/os/events/webhook/${webhookSource}`}
                  onClick={(event) => event.currentTarget.select()}
                  style={{ color: "var(--color-info)", cursor: "pointer" }}
                />
              </>
            )}

            {error && <p style={{ color: "var(--color-danger)" }}>{translateUI(error)}</p>}
            <div className="drawer-actions">
              <button onClick={() => { void saveConfig(); }}>{translateUI("保存")}</button>
              <button className="btn-secondary" onClick={() => setEditType(null)}>{translateUI("取消")}</button>
            </div>
          </div>
        )}
      </Drawer>
    </div>
  );
}
