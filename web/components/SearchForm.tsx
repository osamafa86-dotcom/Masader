import { FACETS, type SearchState } from "@/lib/sections";

/** The site's main search field. Filters already chosen travel with the new words. */
export function SearchForm({ state = { q: "" }, id = "sq", label = "ابحث في كل المواد", autoFocus }: {
  state?: SearchState; id?: string; label?: string; autoFocus?: boolean;
}) {
  return (
    <form action="/search" role="search" className="big-search">
      <label htmlFor={id} className="sr-only">{label}</label>
      <input id={id} name="q" type="search" defaultValue={state.q} placeholder="موضوع أو دولة أو سلاح أو اسم كاتب" autoFocus={autoFocus} />
      {FACETS.map((f) => state[f] && <input key={f} type="hidden" name={f} value={state[f]} />)}
      {state.sort === "newest" && <input type="hidden" name="sort" value="newest" />}
      <button type="submit">ابحث</button>
    </form>
  );
}
