import { describe, it, expect } from "vitest";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import OneMoreRun from "./OneMoreRun";
import { secondsToNextDaily } from "../lib/dailyCountdown";

describe("secondsToNextDaily", () => {
  it("counts down to the next UTC midnight", () => {
    expect(secondsToNextDaily(new Date("2026-12-25T23:59:00Z"))).toBe(60);
    expect(secondsToNextDaily(new Date("2026-12-25T00:00:00Z"))).toBe(86400);
  });
});

describe("OneMoreRun", () => {
  it("offers one next run plus today's Daily after a scenario run", () => {
    render(<MemoryRouter><OneMoreRun /></MemoryRouter>);
    expect(screen.getByText("One more run?")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Run another case file" })).toHaveAttribute("href", "/scenarios");
    expect(screen.getByRole("link", { name: "Today's Daily" })).toHaveAttribute("href", "/daily");
  });

  it("shows only the next-Daily countdown once today's Daily is done", () => {
    render(<MemoryRouter><OneMoreRun dailyDone /></MemoryRouter>);
    expect(screen.getByText(/Next Daily Breach in/)).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Today's Daily" })).not.toBeInTheDocument();
  });
});
