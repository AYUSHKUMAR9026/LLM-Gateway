import { CustomerAuthForm } from "@/components/customer-auth-form";

export default function VerifyEmail() {
  return <main className="login"><section className="panel stack">
    <p className="brand">LLM Gateway</p><h1>Verify email</h1>
    <CustomerAuthForm action="verify-email" />
    <details><summary>Request another token</summary><CustomerAuthForm action="resend-verification" /></details>
  </section></main>;
}
