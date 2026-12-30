"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useRef } from "react";
import { SITE_NAME } from "@/lib/format";
import { COUNTRIES, FILES, sectionHref } from "@/lib/sections";

function CountryLinks({ path }: { path: string }) {
  return <ul className="menu-countries">{COUNTRIES.map((c) => {
    const href = sectionHref("country", c.slug);
    return <li key={c.slug}><Link href={href} aria-current={path === href ? "page" : undefined}>{c.name}</Link></li>;
  })}</ul>;
}

function FileLinks({ path }: { path: string }) {
  return <ul className="menu-files">{FILES.map((f) => {
    const href = sectionHref("file", f.slug);
    return <li key={f.slug}><Link href={href} aria-current={path === href ? "page" : undefined}>{f.name}</Link></li>;
  })}</ul>;
}

export function Masthead() {
  const path = usePathname();
  const bar = useRef<HTMLElement>(null);
  // A menu closes when the reader clicks elsewhere or presses Escape, as menus do.
  useEffect(() => {
    const close = (e: Event) => {
      if (e instanceof KeyboardEvent ? e.key !== "Escape" : bar.current?.contains(e.target as Node)) return;
      bar.current?.querySelectorAll("details[open]").forEach((d) => {
        if (e instanceof KeyboardEvent && d.contains(document.activeElement)) d.querySelector("summary")?.focus();
        d.removeAttribute("open");
      });
    };
    document.addEventListener("click", close);
    document.addEventListener("keydown", close);
    return () => { document.removeEventListener("click", close); document.removeEventListener("keydown", close); };
  }, []);
  if (path.startsWith("/editor")) return <EditorBar />;
  const sources = <Link href="/sources" aria-current={path.startsWith("/sources") ? "page" : undefined}>المصادر</Link>;
  return (
    <header className="masthead" ref={bar}>
      <div className="wrap mast-row">
        <Link href="/" className="wordmark">{SITE_NAME}</Link>
        <nav className="nav" aria-label="الأقسام" key={path}>
          <details name="menu" className={path.startsWith("/countries") ? "here" : undefined}>
            <summary>الدول</summary>
            <div className="menu"><CountryLinks path={path} /></div>
          </details>
          <details name="menu" className={path.startsWith("/files") ? "here" : undefined}>
            <summary>الملفات</summary>
            <div className="menu"><FileLinks path={path} /></div>
          </details>
          {sources}
        </nav>
        <div className="mast-tools">
          {/* The home and search pages carry their own, larger search field. */}
          {path !== "/" && path !== "/search" && (
            <form className="search-box" action="/search" role="search">
              <label htmlFor="q" className="sr-only">ابحث في الموقع</label>
              <input id="q" name="q" type="search" placeholder="ابحث في كل المواد" minLength={2} required />
              <button type="submit">ابحث</button>
            </form>
          )}
          <Link href="/account" className="mast-account">حسابي</Link>
          <div className="mast-phone">
            <Link href="/search">ابحث</Link>
            <details className="mast-menu" key={path}>
              <summary>الأقسام</summary>
              <nav className="menu" aria-label="كل الأقسام">
                <h2>الدول</h2><CountryLinks path={path} />
                <h2>الملفات</h2><FileLinks path={path} />
                <p className="menu-more">{sources}<Link href="/methodology">المنهجية</Link><Link href="/account">حسابي</Link></p>
              </nav>
            </details>
          </div>
        </div>
      </div>
    </header>
  );
}

function EditorBar() {
  return (
    <header className="masthead editor-bar">
      <div className="wrap mast-row">
        <Link href="/editor" className="wordmark">{SITE_NAME} <small>غرفة التحرير</small></Link>
        <nav className="nav" aria-label="أقسام التحرير">
          <Link href="/editor">صف المراجعة</Link>
          <Link href="/editor?stage=failed">المتعثرة</Link>
          <Link href="/editor?stage=published">المنشورة</Link>
          <Link href="/editor/import">استيراد</Link>
          <Link href="/editor/newsletter">النشرة</Link>
          <Link href="/editor/dossiers">المختارات</Link>
          <Link href="/editor/trends">الاتجاهات</Link>
          <Link href="/editor/api-clients">مفاتيح الواجهة</Link>
          <Link href="/editor/security">الأمان</Link>
          <Link href="/editor/glossary">المسرد</Link>
          <Link href="/editor/feedback">بلاغات القرّاء</Link>
          <Link href="/" target="_blank">الموقع العام</Link>
        </nav>
        <div />
      </div>
    </header>
  );
}
