import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "AI PR Monitor & Code Review Dashboard",
  description:
    "Continuously monitor GitHub Pull Requests, run multi-agent Gemini code & security reviews, and ship validated fix suggestions.",
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html lang="en">
      <body className="min-h-screen bg-[#090d16] font-sans text-slate-100 antialiased selection:bg-indigo-500/30">
        {children}
      </body>
    </html>
  );
}
