import "@fontsource/ibm-plex-sans-arabic/400.css";
import "@fontsource/ibm-plex-sans-arabic/500.css";
import "@fontsource/ibm-plex-sans-arabic/600.css";
import "@fontsource/ibm-plex-sans-arabic/700.css";
import "@fontsource-variable/noto-naskh-arabic/index.css";
import "@fontsource/ibm-plex-mono/400.css";
import "./globals.css";
import type { Metadata, Viewport } from "next";
import Link from "next/link";
import { Masthead } from "@/components/Masthead";
import { CONTACT_EMAIL, SITE_NAME, SITE_URL } from "@/lib/format";

export const metadata: Metadata = {
  metadataBase: new URL(SITE_URL),
  title: { default: `${SITE_NAME}: الدراسات الاستراتيجية بالعربية`, template: `%s | ${SITE_NAME}` },
  description: "دراسات الحرب والاستراتيجية بالعربية، مرتّبة بحسب الدول والملفات، من مراكز الفكر والمجلات المحكّمة، مع بحث في الملخصات والنصوص الأصلية.",
  alternates: { types: { "application/rss+xml": "/feed.xml" } },
};

export const viewport: Viewport = {
  themeColor: [
    { media: "(prefers-color-scheme: light)", color: "#f0f2f4" },
    { media: "(prefers-color-scheme: dark)", color: "#14171a" },
  ],
};

const PLATFORM = [
  { href: "/sources", label: "المصادر" },
  { href: "/methodology", label: "المنهجية وسياسة الحقوق" },
  { href: "/glossary", label: "مسرد المصطلحات" },
  { href: "/topics", label: "فهرس الموضوعات" },
  { href: "/dossiers", label: "مختارات المحرّرين" },
  { href: "/trends", label: "الاتجاهات الشهرية" },
];
const FOLLOW = [
  { href: "/subscribe", label: "النشرة الأسبوعية" },
  { href: "/feed.xml", label: "خلاصة RSS" },
  { href: "/developers", label: "الواجهة البرمجية للمؤسسات" },
  { href: "/privacy", label: "الخصوصية" },
  { href: "/terms", label: "شروط الاستخدام" },
];

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="ar" dir="rtl">
      <body>
        <a className="skip-link" href="#content">انتقل إلى المحتوى</a>
        <Masthead />
        <main id="content" className="wrap">{children}</main>
        <footer className="footer">
          <div className="wrap">
            <div>
              <Link href="/" className="brand">{SITE_NAME}</Link>
              <p className="about">
                منصة عربية ترصد مراكز الفكر والمجلات المحكّمة في الدراسات الاستراتيجية والأمنية،
                وتقدّم ملخصاتها وترجماتها للباحث العربي مع احترام حقوق أصحابها.
              </p>
            </div>
            <nav className="cols" aria-labelledby="ft-platform">
              <h2 id="ft-platform">عن المنصة</h2>
              <ul>{PLATFORM.map((l) => <li key={l.href}><Link href={l.href}>{l.label}</Link></li>)}</ul>
            </nav>
            <nav className="cols" aria-labelledby="ft-follow">
              <h2 id="ft-follow">المتابعة والشروط</h2>
              <ul>
                {FOLLOW.map((l) => <li key={l.href}><a href={l.href}>{l.label}</a></li>)}
                {!CONTACT_EMAIL.endsWith("example.org") && <li><a href={`mailto:${CONTACT_EMAIL}`}><bdi dir="ltr">{CONTACT_EMAIL}</bdi></a></li>}
              </ul>
            </nav>
            <nav className="flat" aria-label="روابط الموقع">
              <Link href="/subscribe">النشرة</Link>
              <a href="/feed.xml">RSS</a>
              <Link href="/developers">الواجهة البرمجية</Link>
              <Link href="/privacy">الخصوصية</Link>
              <Link href="/terms">الشروط</Link>
              <Link href="/methodology">المنهجية</Link>
            </nav>
          </div>
        </footer>
      </body>
    </html>
  );
}
