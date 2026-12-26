import Link from "next/link";
import { CustomerCache } from "@/components/customer-cache";

export default function Cache() {
  return <><h1>Cache management</h1><p>Configure exact cache settings on the <Link href="/dashboard/models">Models and optimization page</Link>.</p><CustomerCache /></>;
}
