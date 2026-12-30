import Link from "next/link";
import { api } from "@/lib/api";
import type { FacetRow } from "@/lib/types";
import { arCount, arNumber, NOUNS } from "@/lib/format";
import { FACET_AR, FACETS, searchHref, type Facet, type SearchState } from "@/lib/sections";
import { ArticleList, Pager } from "@/components/ArticleList";
import { SearchForm } from "@/components/SearchForm";

export const dynamic = "force-dynamic";
export const metadata = { title: "البحث" };
const SHOWN = 7;

function FacetGroup({ facet, rows, state }: { facet: Facet; rows: FacetRow[]; state: SearchState }) {
  const chosen = state[facet];
  if (!rows.length) return null;
  const item = (r: FacetRow) => (
    <li key={r.slug}>
      <Link href={searchHref(state, { [facet]: r.slug === chosen ? undefined : r.slug })} aria-current={r.slug === chosen ? "true" : undefined}
        aria-label={r.slug === chosen ? `أزل تصفية ${r.name_ar}` : undefined}>
        <bdi>{r.name_ar}</bdi> <span className="count">{arNumber(r.count)}</span>
      </Link>
    </li>
  );
  const top = rows.filter((r, i) => i < SHOWN || r.slug === chosen);
  const rest = rows.filter((r) => !top.includes(r));
  return (
    <section>
      <h3>{FACET_AR[facet]}</h3>
      <ul>{top.map(item)}</ul>
      {rest.length > 0 && <details><summary>{arNumber(rest.length)} أخرى</summary><ul>{rest.map(item)}</ul></details>}
    </section>
  );
}

export default async function SearchPage({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const sp = await searchParams;
  const one = (k: string) => { const v = sp[k]; return (Array.isArray(v) ? v[0] : v)?.trim() || undefined; };
  const state: SearchState = { q: (one("q") ?? "").slice(0, 200), sort: one("sort") === "newest" ? "newest" : undefined, page: Math.max(1, Number(one("page")) || 1) };
  for (const f of FACETS) state[f] = one(f);
  if (state.year && !/^\d{4}$/.test(state.year)) state.year = undefined;
  const tooShort = state.q.length === 1;
  const res = await api.search(tooShort ? { ...state, q: "" } : state);
  const chosen = FACETS.filter((f) => state[f]);
  const nameOf = (f: Facet) => res.facets[f].find((r) => r.slug === state[f])?.name_ar ?? state[f];
  const asked = state.q.length > 1;
  const byMeaning = res.total - res.by_words;
  return (
    <div className="search-page">
      <h1 className="sr-only">{asked ? `نتائج البحث عن «${state.q}»` : "ابحث وتصفّح كل المواد"}</h1>
      <SearchForm state={state} />
      <details className="search-help">
        <summary>كيف تضبط البحث</summary>
        <ul>
          <li>ضع العبارة بين علامتي تنصيص لتجدها كما هي: <code>&quot;الردع بالمنع&quot;</code></li>
          <li>ضع ناقصاً قبل كلمة لتستبعدها: <code>المسيّرات -أوكرانيا</code></li>
          <li>لا يهم التشكيل ولا الهمزة ولا أداة التعريف. وإن عرف المسرد مقابل المصطلح بلغة أخرى بحث عنه أيضاً.</li>
        </ul>
      </details>
      <div className="search-grid">
        <aside aria-label="تصفية النتائج">
          {/* Always open on wide screens; on a phone the results come first and this box opens the filters. */}
          <div className="filters">
            <input type="checkbox" id="show-filters" className="sr-only" />
            <label htmlFor="show-filters">التصفية بحسب الدولة والملف والمصدر</label>
            <div className="filter-groups">{FACETS.map((f) => <FacetGroup key={f} facet={f} rows={res.facets[f]} state={state} />)}</div>
          </div>
        </aside>
        <section aria-label="النتائج">
          <div className="result-head">
            <p role="status"><strong>{arCount(res.total, asked ? NOUNS.result : NOUNS.item)}</strong>{asked && <> عن «{state.q}»</>}
              {asked && byMeaning > 0 && res.by_words > 0 && <span className="muted">، منها {arNumber(byMeaning)} قريبة في المعنى</span>}</p>
            {asked && res.total > 1 && (
              <nav aria-label="الترتيب">
                <Link href={searchHref(state, { sort: undefined })} aria-current={!state.sort ? "true" : undefined}>الأقرب</Link>
                <Link href={searchHref(state, { sort: "newest" })} aria-current={state.sort ? "true" : undefined}>الأحدث</Link>
              </nav>
            )}
          </div>
          {res.also.length > 0 && <p className="also">بحثنا أيضاً عن {res.also.map((t, i) => <span key={t}>{i > 0 && "، "}<bdi>{t}</bdi></span>)}</p>}
          {chosen.length > 0 && (
            <ul className="chosen" aria-label="التصفية المختارة">
              {chosen.map((f) => <li key={f}><Link href={searchHref(state, { [f]: undefined })} aria-label={`أزل ${nameOf(f)}`}><bdi>{nameOf(f)}</bdi> <span aria-hidden="true">×</span></Link></li>)}
              {chosen.length > 1 && <li><Link className="clear" href={searchHref({ q: state.q, sort: state.sort })}>أزل الكل</Link></li>}
            </ul>
          )}
          <ArticleList items={res.items} empty={
            <><strong>لا نتائج</strong>{chosen.length > 0
              ? <>لا مادة تجمع هذه الكلمات وهذه التصفية. <Link href={searchHref({ q: state.q })}>ابحث بلا تصفية</Link></>
              : <>جرّب كلمة أعمّ، أو المقابل الإنجليزي، أو أزل علامتي التنصيص. <Link href="/#countries">تصفّح بحسب الدولة</Link></>}</>
          } />
          <Pager page={res.page} total={res.total} perPage={res.per_page} base={searchHref(state)} />
        </section>
      </div>
    </div>
  );
}
