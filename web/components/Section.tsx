import Link from "next/link";
import { notFound } from "next/navigation";
import { api, ApiError } from "@/lib/api";
import { arCount, arNumber, NOUNS } from "@/lib/format";
import { FILES, searchHref, sectionHref, type SectionKind } from "@/lib/sections";
import { ArticleList, Pager } from "./ArticleList";

export async function loadSection(kind: SectionKind, slug: string, within?: string, page = 1) {
  try {
    return await api.section(kind, slug, within, page);
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) notFound();
    throw e;
  }
}

/** One open folder: its name on the cover, a tab for each way it divides, and the sheet inside. */
export async function SectionFolder({ kind, slug, within, page }: { kind: SectionKind; slug: string; within?: string; page: number }) {
  const s = await loadSection(kind, slug, within, page);
  const open = s.divisions.find((d) => d.slug === s.within);
  const about = kind === "file" ? FILES.find((f) => f.slug === slug)?.about : undefined;
  const other = s.divided_by;
  const last = s.page * s.per_page >= s.total;
  return (
    <div className="folder">
      <header className="folder-cover">
        <nav className="crumbs" aria-label="مسار التصفّح"><Link href={kind === "country" ? "/#countries" : "/#files"}>{kind === "country" ? "الدول" : "الملفات"}</Link></nav>
        <h1>{s.name_ar}</h1>
        {about && <p className="folder-about">{about}</p>}
        {s.all > 0 && (
          <form action="/search" role="search" className="search-box folder-search">
            <input type="hidden" name={kind} value={slug} />
            <label htmlFor="fq" className="sr-only">ابحث داخل ملف {s.name_ar}</label>
            <input id="fq" name="q" type="search" placeholder="ابحث داخل هذا الملف" minLength={2} required />
            <button type="submit">ابحث</button>
          </form>
        )}
      </header>
      {s.divisions.length > 0 && (
        <nav className="folder-tabs" aria-label={other === "file" ? "بحسب الملف" : "بحسب الدولة"}>
          <Link href={sectionHref(kind, slug)} aria-current={!s.within ? "page" : undefined}>الكل <span className="count">{arNumber(s.all)}</span></Link>
          {s.divisions.map((d) => (
            <Link key={d.slug} href={sectionHref(kind, slug, d.slug)} aria-current={d.slug === s.within ? "page" : undefined}>{d.name_ar} <span className="count">{arNumber(d.count)}</span></Link>
          ))}
        </nav>
      )}
      <div className="folder-sheet">
        <h2 className="sr-only">{open ? `${s.name_ar}، ${open.name_ar}` : "كل المواد"}، {arCount(s.total, NOUNS.item)}</h2>
        {s.items.length > 0 && <ArticleList items={s.items} headingLevel={3} except={slug} />}
        <Pager page={s.page} total={s.total} perPage={s.per_page} base={sectionHref(kind, slug, s.within ?? undefined)} />
        {last && (
          <p className="folder-end">
            {s.all === 0 ? `لم تُنشر بعد مادة محورها ${s.name_ar}. ` : s.all < 15 ? `هذا كل ما نشرته مصادرنا حتى الآن عن ${s.name_ar}. ` : ""}
            <Link href={searchHref({ q: s.name_ar })}>ابحث عن كل ذكر لـ«{s.name_ar}» في بقية المواد</Link>
          </p>
        )}
      </div>
    </div>
  );
}
