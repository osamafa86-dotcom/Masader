import Link from "next/link";
import type { ArticleCard, Match, Run } from "@/lib/types";
import { arCount, arDate, NOUNS } from "@/lib/format";
import { sectionHref } from "@/lib/sections";
import { levelBadge, reviewBadge } from "@/lib/badges";
import { Ar } from "./Ar";

export function journalLine(m: ArticleCard["meta"]): string {
  const parts = [m.volume && `المجلد ${m.volume}`, m.issue && `العدد ${m.issue}`,
    // U+2066/U+2069 isolate the range left-to-right, otherwise "412-435" displays as "435-412" in Arabic text.
    m.start_page && (m.end_page && m.end_page !== m.start_page ? `الصفحات ⁦${m.start_page}–${m.end_page}⁩` : `الصفحة ${m.start_page}`)];
  return parts.filter(Boolean).join("، ");
}

export function Badges({ a, withType = false }: {
  a: Pick<ArticleCard, "publish_level" | "human_reviewed" | "doc_type" | "basis" | "meta" | "source">;
  withType?: boolean;
}) {
  const level = levelBadge({ publish_level: a.publish_level, basis: a.basis, rights_level: a.source.rights_level });
  const review = reviewBadge(a.human_reviewed);
  return (
    <div className="badges">
      <span className={`badge${level.full ? " full" : ""}`}>{level.text}</span>
      <span className={`badge${review.machine ? " machine" : ""}`}>{review.text}</span>
      {a.meta.open_access && <span className="badge">وصول مفتوح لدى الناشر</span>}
      {withType && a.doc_type && <span className="badge">{a.doc_type.name_ar}</span>}
    </div>
  );
}

/** Where else this item is filed: its countries and files, without the section the reader is already in. */
export function FiledIn({ a, except }: { a: Pick<ArticleCard, "countries" | "files">; except?: string }) {
  const links = [...a.countries.map((t) => ({ ...t, href: sectionHref("country", t.slug) })),
    ...a.files.map((t) => ({ ...t, href: sectionHref("file", t.slug) }))].filter((t) => t.slug !== except);
  if (!links.length) return null;
  return <ul className="filed" aria-label="محفوظة في">{links.map((t) => <li key={t.href}><Link href={t.href}>{t.name_ar}</Link></li>)}</ul>;
}

export function Marked({ runs }: { runs: Run[] }) {
  return <>{runs.map((r, i) => (r.hit ? <mark key={i}>{r.t}</mark> : <span key={i}>{r.t}</span>))}</>;
}

export function ArticleList({ items, notes, compact = false, headingLevel = 2, empty, except }: {
  items: (ArticleCard & { match?: Match })[];
  notes?: Record<number, string>;
  compact?: boolean;
  headingLevel?: 2 | 3;
  empty?: React.ReactNode;
  except?: string;
}) {
  if (!items.length) return <p className="empty">{empty ?? "لا توجد مواد منشورة هنا بعد."}</p>;
  const H = compact ? "h3" : (`h${headingLevel}` as "h2" | "h3");
  return (
    <ol className={`entries${compact ? " compact" : ""}`}>
      {items.map((a) => (
        <li key={a.id} className="entry">
          <p className="entry-when">{a.original_published_at ? <time dateTime={a.original_published_at.slice(0, 10)}>{arDate(a.original_published_at)}</time> : "بلا تاريخ"}</p>
          <article>
            <H><Link href={`/articles/${a.id}`}>{a.match ? <Marked runs={a.match.title} /> : a.title_ar}</Link></H>
            <p className="entry-from">
              <Link href={`/sources/${a.source.slug}`}><bdi>{a.source.name_ar}</bdi></Link>
              {a.doc_type && <span>{a.doc_type.name_ar}</span>}
              {a.publish_level === "full" && <span className="full">ترجمة كاملة</span>}
            </p>
            {!compact && (a.match?.snippet.length
              ? <p className="dek"><Marked runs={a.match.snippet} /></p>
              : a.dek_ar && <p className="dek"><Ar text={a.dek_ar} /></p>)}
            {a.match && (a.match.by === "meaning" || a.match.in_original > 0) && (
              <p className="why">{a.match.by === "meaning" ? "قريبة من سؤالك في المعنى"
                : `ورد في النص الأصلي ${arCount(a.match.in_original, NOUNS.time)}`}</p>
            )}
            {!compact && notes?.[a.id] && <div className="note"><h4>ملاحظة المحرّر</h4><p><Ar text={notes[a.id]} /></p></div>}
            {!compact && <FiledIn a={a} except={except} />}
          </article>
        </li>
      ))}
    </ol>
  );
}

export function Pager({ page, total, perPage, base }: { page: number; total: number; perPage: number; base: string }) {
  const pages = Math.ceil(total / perPage);
  if (pages <= 1) return null;
  const sep = base.includes("?") ? "&" : "?";
  return (
    <nav className="pager" aria-label="الصفحات">
      {page > 1 && <Link className="prev" href={`${base}${sep}page=${page - 1}`}>الصفحة السابقة</Link>}
      <span className="where">صفحة {page} من {pages}</span>
      {page < pages && <Link className="next" href={`${base}${sep}page=${page + 1}`}>الصفحة التالية</Link>}
    </nav>
  );
}
