"use client";

import { useMemo, useState } from "react";

type Evidence = {source_url:string;locator:string;excerpt:string;retrieved_at:string};
type Capability = {technology:string;scope:string;availability:string;evidence:Evidence};
type Opportunity = {
  finding_id:string;account_id:string;researcher:string;institution:string;
  affiliation_scope:string;publication:string|null;publication_date:string|null;
  method:string;relevance:string;rationale:string;capability:string;availability:string;scope:string;
  qualification:{level:string;explanation:string;next_action:string;procurement_eligibility:string};
  product_evidence:Evidence;
  evidence:Evidence[];commercial_evidence:Evidence[];unknowns:string[];
};
type Run = {
  mode:string;run_status:string;
  artifact_integrity?:string;
  product:{manufacturer:string|null;family:string|null;category:string;capabilities:Capability[]};
  opportunities:Opportunity[];
  discovery:{mode:string;fixture_provider_attempts:number;external_provider_calls:number;failed_lanes:string[];skipped:Record<string,number>};
  counts:{researchers:number;accounts:number;qualified:number;withheld:number};
  market:{records:{record_id:string;account_id:string;manufacturer:string;model:string|null;kind:string;observed_on:string;evidence:Evidence[]}[];accounts_to_investigate:{account_id:string;installation_status:string}[];note:string};
  compliance:{mode:string;notice:string;comparisons:{requirement:string;declaration:string;status:string;reason:string;critical:boolean}[];contradictions:unknown[]};
  model_usage:{model?:string;attempted_turns?:number;total_tokens?:number};
  limitations:string[];
};
const tabs = ["Opportunities","Product intelligence","Market intelligence","Compliance","Run quality"] as const;

export default function Showcase({data}:{data:Run|null}) {
  const [tab,setTab]=useState<(typeof tabs)[number]>("Opportunities");
  const [query,setQuery]=useState("");
  const [level,setLevel]=useState("all");
  const [selection,setSelection]=useState<string|null>(null);
  const filtered=useMemo(()=> (data?.opportunities??[]).filter(x=>
    [x.researcher,x.institution,x.method,x.publication,x.capability].join(" ").toLowerCase().includes(query.toLowerCase()) &&
    (level==="all"||x.qualification.level===level)),[data,query,level]);
  const selected=filtered.find(x=>x.finding_id+x.account_id===selection)??filtered[0];
  const failedLanes=(data?.discovery.failed_lanes??[]).map(x=>x.replaceAll("_"," "));
  return <main className="min-h-screen bg-slate-50 text-slate-900">
    <header className="border-b border-slate-200 bg-white px-6 py-5 lg:px-12">
      <div className="mx-auto flex max-w-7xl items-center justify-between gap-4">
        <div><p className="text-sm font-medium text-teal-700">Scientific research workflow</p><h1 className="mt-1 text-2xl font-semibold tracking-tight">Scientra <span className="ml-2 hidden text-sm font-normal text-slate-500 sm:inline">Research workspace</span></h1></div>
        <span className="rounded-full border border-amber-200 bg-amber-50 px-3 py-1 text-xs font-medium text-amber-900">Local · replay only</span>
      </div>
    </header>
    <div className="mx-auto max-w-7xl px-6 py-8 lg:px-12">
      <div className="mb-7 flex flex-wrap items-end justify-between gap-3">
        <div><p className="text-sm text-slate-500">Manufacturer portfolio / Scientific research</p><h2 className="mt-2 text-2xl font-semibold tracking-tight md:text-3xl">{data?.product.family??"Awaiting an executed research run"}</h2><p className="mt-2 text-sm text-slate-600">{data?.product.manufacturer??"No verified research artifacts loaded."} · {data?`${data.run_status.replaceAll("_"," ")} · ${data.mode}`:"Not connected"}</p></div>
        <div className="flex gap-2">
          <a className="rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm" href="/workflow">Open research workflow</a>
          <a className="rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm" href="/showcase">Refresh run</a>
        </div>
      </div>
      {data?.run_status==="partial_discovery"&&<aside role="status" className="mb-6 border-l-4 border-amber-500 bg-amber-50 px-5 py-4 text-sm text-amber-950"><p className="font-semibold">Partial discovery</p><p className="mt-1">The {failedLanes.join(" and ")||"discovery"} fixture lane failed. Results are incomplete; this is saved-evidence replay, not live market coverage. {data.discovery.fixture_provider_attempts} fixture attempts · {data.discovery.external_provider_calls} external calls.</p></aside>}
      {!data && <section className="mb-6 rounded-lg border border-amber-200 bg-amber-50 p-5 text-sm text-amber-900">No authorized replay artifact is available. Complete the local Luna workflow and configure the server-only showcase token and run directory. No sample researcher records are substituted.</section>}
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        {([["Researcher records",data?.counts.researchers],["Affiliation records",data?.counts.accounts],["L1–L5 evidence stages",data?.counts.qualified],["Withheld findings",data?.counts.withheld]] as const).map(([name,value])=><div key={name} className="rounded-xl border border-slate-200 bg-white p-5"><p className="text-xs font-medium text-slate-500">{name}</p><p className="mt-3 text-3xl font-semibold tabular-nums">{value??"—"}</p></div>)}
      </div>
      <nav aria-label="Workspace views" className="mt-7 flex gap-5 overflow-x-auto border-b border-slate-200">
        {tabs.map(t=><button key={t} aria-pressed={tab===t} onClick={()=>setTab(t)} className={"whitespace-nowrap border-b-2 px-1 py-3 text-sm font-medium "+(tab===t?"border-teal-700 text-teal-800":"border-transparent text-slate-500")}>{t}</button>)}
      </nav>
      {tab==="Opportunities" && <div className="mt-5 grid max-w-5xl grid-cols-1 gap-4">
        <section className="overflow-hidden rounded-xl border border-slate-200 bg-white">
          <div className="flex flex-wrap gap-2 border-b border-slate-200 p-4"><input aria-label="Search researchers" placeholder="Search researchers, methods, institutions" value={query} onChange={e=>setQuery(e.target.value)} className="min-w-40 flex-1 rounded-md border border-slate-300 px-3 py-2 text-sm"/><select aria-label="Qualification stage" value={level} onChange={e=>setLevel(e.target.value)} className="rounded-md border border-slate-300 px-3 py-2 text-sm"><option value="all">All stages</option>{["L1","L2","L3","L4","L5"].map(x=><option key={x} value={x}>{x}</option>)}<option value="unknown">Unqualified</option></select></div>
          {filtered.length===0?<p className="p-6 text-sm text-slate-500">No matching supported findings.</p>:filtered.map(o=><button key={o.finding_id+o.account_id} onClick={()=>setSelection(o.finding_id+o.account_id)} className={"block w-full border-b border-slate-100 p-4 text-left hover:bg-slate-50 "+(selected===o?"bg-teal-50":"")}><div className="flex items-start justify-between gap-3"><div><h3 className="font-semibold">{o.researcher}</h3><p className="mt-1 text-sm text-slate-600">{o.institution}</p></div><span className="rounded bg-slate-100 px-2 py-1 text-xs">{o.qualification.level}</span></div><p className="mt-3 text-sm">{o.method}</p><p className="mt-1 text-xs text-slate-500">{o.publication_date??"Undated"} · {o.affiliation_scope.replaceAll("_"," ")}</p></button>)}
        </section>
        <section className="rounded-xl border border-slate-200 bg-white p-5">
          {selected?<><p className="text-xs font-semibold uppercase tracking-wide text-teal-700">Evidence-backed finding</p><h3 className="mt-2 text-xl font-semibold">{selected.researcher}</h3><p className="mt-2 text-sm text-slate-600">{selected.publication??"Institution profile"}</p><p className="mt-3 text-sm"><span className="font-medium">Scientific relevance:</span> {selected.relevance.replaceAll("_"," ")}</p><p className="mt-3 text-sm">{selected.rationale}</p><div className="my-4 rounded-lg bg-slate-50 p-4 text-sm"><p className="font-semibold">{selected.qualification.explanation}</p><p className="mt-2 text-slate-600">Next action: {selected.qualification.next_action}</p><p className="mt-2 text-slate-600">Product: {selected.capability} · {selected.availability}</p><p className="mt-3 border-t border-slate-200 pt-3 text-slate-700">L6 needs human sales confirmation. This replay cannot advance that stage.</p></div><h4 className="font-semibold">Original research evidence</h4>{selected.evidence.map((e,i)=><div key={i} className="mt-3 rounded-lg border border-slate-200 p-3"><a href={e.source_url} target="_blank" rel="noopener noreferrer" className="break-all text-xs font-medium text-teal-800 underline">Open research source</a><p className="mt-1 text-xs text-slate-500">{e.locator} · retrieved {e.retrieved_at.slice(0,10)}</p><blockquote className="mt-2 border-l-2 border-teal-600 pl-3 text-sm">{e.excerpt}</blockquote></div>)}<h4 className="mt-4 font-semibold">Manufacturer capability evidence</h4><div className="mt-3 rounded-lg border border-slate-200 p-3"><a href={selected.product_evidence.source_url} target="_blank" rel="noopener noreferrer" className="break-all text-xs font-medium text-teal-800 underline">Open manufacturer source</a><p className="mt-1 text-xs text-slate-500">{selected.product_evidence.locator} · retrieved {selected.product_evidence.retrieved_at.slice(0,10)}</p><blockquote className="mt-2 border-l-2 border-teal-600 pl-3 text-sm">{selected.product_evidence.excerpt}</blockquote></div><p className="mt-4 text-xs text-slate-500">Unknown: {selected.unknowns.join(", ")}. Scientific relevance is not buying intent.</p></>:<p className="text-sm text-slate-500">Select a verified finding to inspect original evidence.</p>}
        </section>
      </div>}
      {tab==="Product intelligence" && <section className="mt-5 rounded-xl border border-slate-200 bg-white p-6"><h3 className="text-lg font-semibold">Scientific capability profile</h3><p className="mt-2 text-sm text-slate-600">Market category: {data?.product.category??"unknown"}. Source-derived capabilities; optional configurations are not installed specifications.</p><div className="mt-4 space-y-4">{data?.product.capabilities.map((c,i)=><article key={i} className="border-t border-slate-200 pt-4"><p className="font-medium">{c.technology}</p><p className="mt-1 text-sm text-slate-600">{c.scope} · {c.availability}</p><a className="mt-2 inline-block text-xs font-medium text-teal-800 underline" href={c.evidence.source_url} target="_blank" rel="noopener noreferrer">Open manufacturer source</a><p className="mt-1 text-xs text-slate-500">{c.evidence.locator} · retrieved {c.evidence.retrieved_at.slice(0,10)}</p><blockquote className="mt-2 border-l-2 border-teal-600 pl-3 text-sm">{c.evidence.excerpt}</blockquote></article>)}</div></section>}
      {tab==="Market intelligence" && <section className="mt-5 rounded-xl border border-slate-200 bg-white p-6"><h3 className="text-lg font-semibold">Documented market coverage</h3><p className="mt-3 text-sm">Verified installation and award records in this run: {data?.market.records.length??0}</p><p className="mt-2 text-sm text-slate-600">{data?.market.note??"No market records available."}</p><p className="mt-4 text-sm text-slate-600">Accounts requiring installation research: {data?.market.accounts_to_investigate.length??0}. Unknown is not uncovered market share.</p><div className="mt-5 space-y-3">{data?.market.records.map(r=><article key={r.record_id} className="rounded-lg border border-slate-200 p-4"><h4 className="font-semibold">{r.manufacturer} {r.model??""}</h4><p className="mt-1 text-sm text-slate-600">{r.kind.replaceAll("_"," ")} · {r.observed_on}</p>{r.evidence.map((e,i)=><div key={i} className="mt-2 text-sm"><a className="text-teal-800 underline" href={e.source_url} target="_blank" rel="noopener noreferrer">{e.locator}</a><p>{e.excerpt}</p></div>)}</article>)}</div></section>}
      {tab==="Compliance" && <section className="mt-5 rounded-xl border border-slate-200 bg-white p-6"><h3 className="text-lg font-semibold">Compliance comparison · synthetic fixture</h3><p className="mt-3 text-sm text-slate-600">These comparisons are synthetic tests only; no customer requirements or manufacturer-issued declarations are loaded. Document upload, semantic alignment and the full auditor UI remain pending. No manufacturer commitment is generated here.</p>{data?.compliance&&<div className="mt-5"><p className="rounded bg-amber-50 p-3 text-sm text-amber-900">{data.compliance.notice}</p>{data.compliance.comparisons.map((r,i)=><article key={i} className="mt-3 rounded-lg border border-slate-200 p-4"><div className="flex justify-between gap-2"><p className="font-medium">{r.requirement}</p><span className={r.status==="mismatch"?"text-sm font-semibold text-red-700":"text-sm font-semibold text-teal-700"}>{r.status}</span></div><p className="mt-2 text-sm">{r.declaration}</p><p className="mt-2 text-xs text-slate-500">{r.reason}</p></article>)}<p className="mt-4 text-sm">Contradictory declarations detected: {data.compliance.contradictions.length}</p></div>}</section>}
      {tab==="Run quality" && <section className="mt-5 rounded-xl border border-slate-200 bg-white p-6"><h3 className="text-lg font-semibold">Research audit</h3><dl className="mt-4 grid grid-cols-2 gap-4 text-sm"><dt>Artifact integrity</dt><dd>{data?.artifact_integrity??"Not reported"}</dd><dt>Model</dt><dd>{data?.model_usage.model??"Not executed"}</dd><dt>Attempted turns</dt><dd>{data?.model_usage.attempted_turns??"—"}</dd><dt>Total reported tokens</dt><dd>{data?.model_usage.total_tokens??"—"}</dd><dt>Mode</dt><dd>{data?.mode??"No run"}</dd><dt>Fixture provider attempts</dt><dd>{data?.discovery.fixture_provider_attempts??"—"}</dd><dt>External provider calls</dt><dd>{data?.discovery.external_provider_calls??"—"}</dd><dt>Incomplete lanes</dt><dd>{failedLanes.join(", ")||"None reported"}</dd></dl><p className="mt-4 text-sm text-slate-500">{data?.limitations.join(" · ")??"No evaluation result."} · Independent top-20 domain review remains required.</p></section>}
    </div>
  </main>;
}
