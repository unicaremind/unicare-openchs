import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "OpenCHS · 分组工作台",
  description: "OpenCHS DRG / DIP 病例研究与分组路径工作台",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return <html lang="zh-CN"><body>{children}</body></html>;
}
