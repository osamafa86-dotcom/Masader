import type { Metadata } from "next";
import { loadSection, SectionFolder } from "@/components/Section";

export const revalidate = 60;
type Props = { params: Promise<{ slug: string }>; searchParams: Promise<{ file?: string; page?: string }> };

export async function generateMetadata({ params }: Props): Promise<Metadata> {
  const s = await loadSection("country", (await params).slug);
  return { title: s.name_ar, description: `أحدث الدراسات والتحليلات عن ${s.name_ar}، مترجمة وملخّصة بالعربية من مراكز الفكر والمجلات المتخصصة.` };
}

export default async function Page({ params, searchParams }: Props) {
  const [{ slug }, sp] = await Promise.all([params, searchParams]);
  return <SectionFolder kind="country" slug={slug} within={sp.file} page={Number(sp.page) || 1} />;
}
