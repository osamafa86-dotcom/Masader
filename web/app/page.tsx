import Link from "next/link";
import { connection } from "next/server";
import { api } from "@/lib/api";
import type { SectionRow } from "@/lib/types";
import { arCount, arDate, arNumber, NOUNS } from "@/lib/format";
import { FILES, sectionHref } from "@/lib/sections";
import { ArticleList } from "@/components/ArticleList";
import { SearchForm } from "@/components/SearchForm";

function Drawer({ rows }: { rows: SectionRow[] }) {
  return (
    <ul className="drawer">
      {rows.map((c) => (
        <li key={c.slug}>
          <Link href={sectionHref("country", c.slug)}><span className="name">{c.name_ar}</span>{" "}
            <span className="count" aria-label={arCount(c.count, NOUNS.item)}>{arNumber(c.count)}</span></Link>
        </li>
      ))}
    </ul>
  );
}

function FileCard({ row, about, titles }: { row: SectionRow; about: string; titles: number }) {
  const href = sectionHref("file", row.slug);
  return (
    <article className="file">
      <h3><Link href={href}>{row.name_ar}</Link> <span className="count" aria-label={arCount(row.count, NOUNS.item)}>{arNumber(row.count)}</span></h3>
      <p className="about">{about}</p>
      {row.latest.length > 0 && (
        <ul>
          {row.latest.slice(0, titles).map((a) => (
            <li key={a.id}><Link href={`/articles/${a.id}`}>{a.title_ar}</Link>{a.date && <time dateTime={a.date.slice(0, 10)}>{arDate(a.date)}</time>}</li>
          ))}
        </ul>
      )}
    </article>
  );
}

export default async function Home() {
  await connection(); // rendered on request: the image is built where no engine is running
  const [sections, latest] = await Promise.all([api.sections(), api.articles({ sort: "original", per_page: 8 })]);
  const cards = (war: boolean) => FILES.filter((f) => f.war === war).map((f) => {
    const row = sections.file.find((r) => r.slug === f.slug);
    return row && <FileCard key={f.slug} row={row} about={f.about} titles={war ? 3 : 2} />;
  });
  return (
    <div className="home">
      <section className="home-search">
        <h1>دراسات الحرب والاستراتيجية بالعربية</h1>
        <SearchForm label="ابحث في كل المواد" />
        <p>اكتب بالعربية أو الإنجليزية. يقرأ البحث الملخصات والنصوص الأصلية، ويجد القريب في المعنى وإن اختلفت الكلمات. <Link href="/search">تصفّح {arCount(latest.total, NOUNS.item)} بالتصفية</Link></p>
      </section>

      <section aria-labelledby="countries">
        <h2 id="countries">الدول</h2>
        <Drawer rows={sections.country} />
      </section>

      <section aria-labelledby="files">
        <h2 id="files">الملفات</h2>
        <div className="files wars">{cards(true)}</div>
        <div className="files studies">{cards(false)}</div>
      </section>

      <section aria-labelledby="latest">
        <h2 id="latest">الأحدث</h2>
        <ArticleList items={latest.items} headingLevel={3} compact empty="لم تُنشر مواد بعد. تظهر هنا بعد ترجمتها وفحصها." />
        <p className="after"><Link href="/search">كل المواد من الأحدث إلى الأقدم</Link></p>
      </section>
    </div>
  );
}
