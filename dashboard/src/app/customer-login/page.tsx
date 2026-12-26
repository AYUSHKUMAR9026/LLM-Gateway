import Link from "next/link";
import { CustomerAuthForm } from "@/components/customer-auth-form";

export default function CustomerLogin() {
  return <main className="login"><section className="panel stack">
    <p className="brand">LLM Gateway</p><h1>Customer sign in</h1>
    <CustomerAuthForm action="login" />
    <Link href="/signup">Create an account</Link>
    <Link href="/forgot-password">Forgot password?</Link>
    <Link href="/verify-email">Verify email</Link>
  </section></main>;
}
