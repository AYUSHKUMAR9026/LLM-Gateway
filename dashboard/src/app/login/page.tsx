import { LoginForm } from "@/components/login-form";
import Link from "next/link";

export default async function Login({ searchParams }: { searchParams: Promise<{ expired?: string }> }) {
  const { expired } = await searchParams;
  return <main className="login"><section className="panel">
    <p className="brand">LLM Gateway</p>
    <h1>Admin sign in</h1>
    {expired === "1" && <p role="status" className="notice">Your session expired. Sign in to continue.</p>}
    <LoginForm />
    <p className="muted"><Link href="/welcome">Customer website</Link> · <Link href="/customer-login">Customer sign in</Link></p>
  </section></main>;
}
