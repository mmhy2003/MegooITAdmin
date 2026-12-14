import type { Metadata } from "next";
import { Suspense } from "react";
import { ProfilePage } from "@/components/profile/profile-page";

export const metadata: Metadata = { title: "Profile and security" };

export default function ProfileRoute() {
  return (
    <Suspense>
      <ProfilePage />
    </Suspense>
  );
}
