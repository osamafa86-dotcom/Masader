import type { ArticleDetail } from "./types";

/**
 * The publisher's own page, machine-translated by Google on the reader's click. It gives the whole text in Arabic where the
 * rights do not let us publish a translation: nothing is copied here. Only for pages whose full text is open to readers.
 */
export function originalInArabic(a: Pick<ArticleDetail, "url" | "basis" | "publish_level" | "source_language">): string | null {
  if (a.publish_level === "full" || a.basis !== "full_text" || a.source_language === "ar" || /\.pdf($|\?)/i.test(a.url)) return null;
  return `https://translate.google.com/translate?sl=${encodeURIComponent(a.source_language)}&tl=ar&hl=ar&u=${encodeURIComponent(a.url)}`;
}
