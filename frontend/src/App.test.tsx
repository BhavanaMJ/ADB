import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi, beforeEach, afterEach } from "vitest";
import App from "./App";

describe("App", () => {
  beforeEach(() => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue({
        ok: true,
        json: async () => ({
          status: "ok",
          service: "ADB (Autonomous Dataset Builder)",
          version: "0.1.0",
          environment: "development",
        }),
      })
    );
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("renders the Autonomous Dataset Builder heading", async () => {
    render(<App />);
    expect(
      screen.getByRole("heading", { name: /Autonomous Dataset Builder/i })
    ).toBeInTheDocument();
    expect(await screen.findByText(/Connected/i)).toBeInTheDocument();
  });
});
