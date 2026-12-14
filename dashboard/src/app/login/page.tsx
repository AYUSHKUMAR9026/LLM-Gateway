import { LoginForm } from "@/components/login-form";

export default async function Login({ searchParams }: { searchParams: Promise<{ expired?: string }> }) {
  const { expired } = await searchParams;
  return <main className="login"><section className="panel">
    <p className="brand">LLM Gateway</p>
    <h1>Admin sign in</h1>
    {expired === "1" && <p role="status" className="notice">Your session expired. Sign in to continue.</p>}
    <LoginForm />
  </section></main>;
}
