import React, { useEffect, useState } from "react";
import { api } from "../api";

const LISTENS = ["拒绝", "允许撤"];

export default function Media() {
  const [rows, setRows] = useState([]);
  const [err, setErr] = useState("");
  const [receipt, setReceipt] = useState(null);
  const [listen, setListen] = useState("未定");
  const [ledger, setLedger] = useState([]);
  const [half, setHalf] = useState([]);
  const [ghost, setGhost] = useState(null);
  const [dirtyByMedia, setDirtyByMedia] = useState({});
  // 六面同屏: 介质·在途·盘面·映射·擦除·核读
  const [panel, setPanel] = useState({
    在途: [], 盘面: [], 映射: [], 擦除: [], 核读: [],
  });

  // 同一窗口并发拉取所有面, 避免"先看列表隔很久再看在途".
  const load = async () => {
    try {
      const [media, inflight, face, map, erase, verify, led, hf, g, ls, inflightAll, faceAll] = await Promise.all([
        api("/介质"),
        api("/在途"),
        api("/盘面"),
        api("/映射"),
        api("/擦除"),
        api("/核读"),
        api("/撤脏册16"),
        api("/撤脏半16"),
        api("/幽灵映射"),
        api("/介质/撤卡听法"),
        api("/在途/全表"),
        api("/盘面/全表"),
      ]);
      setRows(media);
      setPanel({ 在途: inflight, 盘面: face, 映射: map, 擦除: erase, 核读: verify });
      // 每张卡自己的脏态 (错位行 + 残留块), 用于列表同屏标注.
      const byMedia = {};
      for (const a of inflightAll) {
        byMedia[a.media_id] = { ...(byMedia[a.media_id] || {}), 错位: (byMedia[a.media_id]?.错位 || 0) + 1 };
      }
      for (const c of faceAll) {
        if (c.kind !== "残留") continue;
        byMedia[c.media_id] = { ...(byMedia[c.media_id] || {}), 残留: (byMedia[c.media_id]?.残留 || 0) + 1 };
      }
      setDirtyByMedia(byMedia);
      setLedger(led);
      setHalf(hf);
      setGhost(g);
      setListen(ls.listen || "未定");
    } catch (e) {
      setErr(e.message);
    }
  };

  useEffect(() => { load(); }, []);

  const act = async (path, body) => {
    setErr("");
    setReceipt(null);
    try {
      const res = await api(path, { method: "POST", body: JSON.stringify(body) });
      setReceipt({ ok: true, data: res });
      await load();
    } catch (e) {
      // 两听法都算回执: 拒绝是 409, 把结构化 detail 原样亮出来.
      setReceipt({ ok: false, data: e.payload ?? { message: e.message }, status: e.status });
      await load();
    }
  };

  const retire = (r) => {
    const body = { media_id: r.id };
    if (listen !== "未定") body.listen = listen;
    return act("/介质/撤卡", body);
  };

  const dirtyOf = (r) => {
    const d = dirtyByMedia[r.id];
    if (!d) return "无错位";
    const parts = [];
    if (d.错位) parts.push(`错位${d.错位}`);
    if (d.残留) parts.push(`残留${d.残留}`);
    return parts.join(" ") || "无错位";
  };

  return (
    <section className="sheet">
      <h2>介质</h2>
      {err && <p className="err">{err}</p>}

      <div className="form-line">
        <span>撤卡听法</span>
        <select value={listen} onChange={(e) => setListen(e.target.value)}>
          <option value="未定">未定（脏态下必拒）</option>
          {LISTENS.map((l) => <option key={l} value={l}>{l}</option>)}
        </select>
        <button className="ghost" onClick={() => act("/介质/撤卡听法", { listen: listen === "未定" ? "拒绝" : listen })}>
          持久化听法
        </button>
        <span className="tag">{listen || "未定"}</span>
      </div>

      <table>
        <thead>
          <tr><th>名称</th><th>数据块</th><th>备块</th><th>当前</th><th>冻结</th><th>脏态</th><th>动作</th></tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.id}>
              <td>{r.name}</td>
              <td>{r.data_count}</td>
              <td>{r.spare_count}</td>
              <td>{r.active}</td>
              <td>{r.frozen}</td>
              <td>{dirtyOf(r)}</td>
              <td>
                <button className="ghost" onClick={() => act("/介质/切换", { media_id: r.id })}>切到这张</button>
                <button className="ghost" onClick={() => act("/介质/冻结", { frozen: r.frozen !== "是" })}>
                  {r.frozen === "是" ? "解冻" : "冻结"}
                </button>
                <button className="ghost" onClick={() => retire(r)}>撤卡</button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>

      {receipt && (
        <div className={`card ${receipt.ok ? "" : "warn"}`}>
          <h3>{receipt.ok ? "撤卡回执 · 已撤" : `撤卡回执 · ${receipt.status ?? "拒绝"}`}</h3>
          <pre>{JSON.stringify(receipt.data, null, 2)}</pre>
        </div>
      )}

      <h3>六面同屏</h3>
      <div className="panes">
        <Pane title="在途" cols={["逻辑号", "物理号", "对齐"]}
          rows={panel.在途.map((x) => [x.lba, x.phys_no, x.align])} empty="无错位" />
        <Pane title="映射" cols={["逻辑号", "物理号", "对齐"]}
          rows={panel.映射.map((x) => [x.lba, x.phys_no, x.align])} empty="无映射" />
        <Pane title="盘面" cols={["物", "状态", "逻辑号"]}
          rows={panel.盘面.map((x) => [x.phys_no, x.kind, x.lba ?? "无"])} empty="无块" />
        <Pane title="擦除" cols={["物", "状态"]}
          rows={panel.擦除.map((x) => [x.phys_no, x.state])} empty="无擦除行" />
        <Pane title="核读" cols={["种类", "投影"]}
          rows={panel.核读.map((x) => [x.kind, x.projection])} empty="无投影" />
        <Pane title="介质" cols={["名称", "当前"]}
          rows={rows.map((x) => [x.name, x.active])} empty="无介质" />
      </div>

      <h3>撤脏册16</h3>
      <table>
        <thead><tr><th>听法</th><th>卡名</th><th>撤前卡名全集</th><th>脏态种类</th><th>撤后卡有无</th><th>脏态去向</th></tr></thead>
        <tbody>
          {ledger.map((e) => (
            <tr key={e.id}>
              <td>{e.听法}</td>
              <td>{e.media_name}</td>
              <td>{(e.撤前卡名全集 || []).join("、")}</td>
              <td>{(e.脏态种类 || []).join("、") || "无"}</td>
              <td>{e.撤后卡有无 ? e.撤后卡有无.name : "无（已撤）"}</td>
              <td>{e.脏态去向}</td>
            </tr>
          ))}
        </tbody>
      </table>

      <h3>撤脏半16</h3>
      <table>
        <thead><tr><th>卡名</th><th>听法</th><th>水位</th><th>同回</th><th>说明</th></tr></thead>
        <tbody>
          {half.map((e) => (
            <tr key={e.id}>
              <td>{e.media_name}</td><td>{e.listen}</td><td>{e.stage}</td>
              <td>{e.同回 ? "是" : "否"}</td><td>{e.detail}</td>
            </tr>
          ))}
        </tbody>
      </table>

      <h3>幽灵映射检索</h3>
      <p className="muted">范围: {ghost ? (ghost.范围 || []).join("、") : "—"} · 命中 {(ghost?.hits || []).length} 条</p>
      {ghost && ghost.hits.length > 0 && (
        <pre className="err">{JSON.stringify(ghost.hits, null, 2)}</pre>
      )}
    </section>
  );
}

function Pane({ title, cols, rows, empty }) {
  return (
    <div className="pane">
      <h4>{title}</h4>
      {rows.length === 0 ? <p className="muted">{empty || "空"}</p> : (
        <table>
          <thead><tr>{cols.map((c) => <th key={c}>{c}</th>)}</tr></thead>
          <tbody>{rows.map((r, i) => <tr key={i}>{r.map((c, j) => <td key={j}>{c}</td>)}</tr>)}</tbody>
        </table>
      )}
    </div>
  );
}
