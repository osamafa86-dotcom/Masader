/** The two ways into the site. Names and order match engine/marsad/data/taxonomy.yaml; a test compares them. */
export type SectionKind = "country" | "file";

export const COUNTRIES: { slug: string; name: string }[] = [
  { slug: "palestine", name: "فلسطين" }, { slug: "syria", name: "سوريا" }, { slug: "turkey", name: "تركيا" },
  { slug: "iran", name: "إيران" }, { slug: "israel", name: "إسرائيل" }, { slug: "yemen", name: "اليمن" },
  { slug: "iraq", name: "العراق" }, { slug: "lebanon", name: "لبنان" }, { slug: "russia", name: "روسيا" },
  { slug: "ukraine", name: "أوكرانيا" }, { slug: "china", name: "الصين" }, { slug: "usa", name: "أمريكا" },
];

export const FILES: { slug: string; name: string; about: string; war: boolean }[] = [
  { slug: "russia-ukraine-war", name: "الحرب الروسية الأوكرانية", war: true, about: "الجبهات والدعم والعقوبات والمفاوضات، والدروس التي تستخلصها الجيوش منها." },
  { slug: "iran-israel-us-war", name: "حرب إيران وإسرائيل وأمريكا", war: true, about: "الضربات والردع والملف النووي، وحلفاء إيران والملاحة في الخليج." },
  { slug: "irregular-wars", name: "الحروب غير النظامية", war: true, about: "المليشيات والتمرد والحرب بالوكالة، من اليمن والساحل الأفريقي إلى غيرهما." },
  { slug: "modern-warfare", name: "الحروب الحديثة والذكاء الاصطناعي", war: false, about: "المسيّرات والأتمتة والحرب الإلكترونية والسيبرانية والفضاء." },
  { slug: "weapons", name: "الأسلحة", war: false, about: "الصواريخ والذخائر والمنصات والسلاح النووي، وتصنيعها وشراؤها." },
  { slug: "military-history", name: "التاريخ العسكري", war: false, about: "حروب الماضي وجيوشه وقادته كما يقرؤها المؤرخون." },
  { slug: "doctrine", name: "العقائد والفكر العسكري", war: false, about: "النظرية الاستراتيجية وفن العمليات والقيادة والتعليم العسكري." },
];

export const sectionHref = (kind: SectionKind, slug: string, within?: string) =>
  `/${kind === "country" ? "countries" : "files"}/${slug}${within ? `?${kind === "country" ? "file" : "country"}=${within}` : ""}`;

export const FACETS = ["country", "file", "doc_type", "source", "year"] as const;
export type Facet = (typeof FACETS)[number];
export const FACET_AR: Record<Facet, string> = { country: "الدولة", file: "الملف", doc_type: "نوع المادة", source: "المصدر", year: "سنة النشر" };
export type SearchState = { q: string; sort?: string; page?: number } & Partial<Record<Facet, string>>;

/** The address of a search, leaving out what is at its default. Changing anything starts again at page one. */
export function searchHref(state: SearchState, change: Partial<SearchState> = {}): string {
  const s = { ...state, page: undefined, ...change };
  const p = new URLSearchParams();
  if (s.q) p.set("q", s.q);
  for (const f of FACETS) if (s[f]) p.set(f, s[f]!);
  if (s.sort === "newest") p.set("sort", "newest");
  if (s.page && s.page > 1) p.set("page", String(s.page));
  const query = p.toString();
  return query ? `/search?${query}` : "/search";
}
