import { renderHook, act } from "@testing-library/react";
import { useSystemMonitoring } from "@/hooks/useSystemMonitoring";
import * as connections from "@/lib/connections";
import { vi, describe, beforeEach, afterEach, it, expect } from "vitest";

// Mock connections lib
vi.mock("@/lib/connections", () => ({
  getActiveProxyUrl: vi.fn(() => "http://localhost:8000"),
  fetchTouka: vi.fn(),
}));

describe("useSystemMonitoring", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("should initialize with default stats", () => {
    const { result } = renderHook(() => useSystemMonitoring(false));
    expect(result.current.connected).toBe(false);
    expect(result.current.latency).toBe("...");
    expect(result.current.activeModels).toEqual([]);
  });

  it("should fetch data when activated", async () => {
    const mockFetch = connections.fetchTouka as any;
    mockFetch.mockResolvedValue({
      ok: true,
      json: async () => ({ data: [], memories: [] }),
    });

    renderHook(() => useSystemMonitoring(true));

    expect(mockFetch).toHaveBeenCalled();
  });

  it("should set connected to false on fetch error", async () => {
    const mockFetch = connections.fetchTouka as any;
    mockFetch.mockRejectedValue(new Error("Network error"));

    const { result } = renderHook(() => useSystemMonitoring(true));

    await act(async () => {
      // Allow async effects to run
    });

    expect(result.current.connected).toBe(false);
    expect(result.current.latency).toBe("Error");
  });

  it("should set up polling interval when active", async () => {
    const mockFetch = connections.fetchTouka as any;
    mockFetch.mockResolvedValue({
      ok: true,
      json: async () => ({}),
    });

    renderHook(() => useSystemMonitoring(true));

    await act(async () => {
      vi.advanceTimersByTime(8000);
    });

    // Initial call + 1 interval call
    expect(mockFetch).toHaveBeenCalledTimes(2 * 6); // 6 endpoints
  });

  it("no longer requests the removed emergence endpoint and still maps stats and memories", async () => {
    const mockFetch = connections.fetchTouka as any;
    const tokenUsage = { Alice: { OpenAI: { prompt_tokens: 10, completion_tokens: 2 } } };
    const bodies: Record<string, unknown> = {
      "/v1/stats": { token_usage: tokenUsage, interrupted_runs: [{ session_id: "s1" }] },
      "/v1/memory/list": { memories: [{}, {}, {}] },
    };
    mockFetch.mockImplementation(async (_url: string, path: string) => ({
      ok: true,
      json: async () => bodies[path] ?? {},
    }));

    const { result } = renderHook(() => useSystemMonitoring(true));
    await act(async () => {});

    const paths = mockFetch.mock.calls.map((call: unknown[]) => call[1]);
    expect(paths.some((p: string) => p.includes("emergence"))).toBe(false);
    expect(result.current).not.toHaveProperty("emergence");
    expect(result.current.tokenUsage).toEqual(tokenUsage);
    expect(result.current.interruptedRuns).toEqual([{ session_id: "s1" }]);
    expect(result.current.memStats).toEqual({ memory_load: 3, status: "Connected" });
  });

  // ADR-0364／A2：網頁那一輪（kind=turn）也交給通知，通知對它顯示「開啟對話」
  it("keeps interrupted web turns for the notice", async () => {
    const mockFetch = connections.fetchTouka as any;
    const heartbeat = { kind: "heartbeat", session_id: "h1", agent: "Alice", total: 2 };
    const bodies: Record<string, unknown> = {
      "/v1/stats": {
        interrupted_runs: [heartbeat, { kind: "turn", session_id: "t1", agent: "Alice" }, { session_id: "old" }],
      },
    };
    mockFetch.mockImplementation(async (_url: string, path: string) => ({
      ok: true,
      json: async () => bodies[path] ?? {},
    }));

    const { result } = renderHook(() => useSystemMonitoring(true));
    await act(async () => {});

    expect(result.current.interruptedRuns).toEqual([heartbeat, { kind: "turn", session_id: "t1", agent: "Alice" }, { session_id: "old" }]);
  });

  it("should clear interval on unmount or deactivation", () => {
    const clearIntervalSpy = vi.spyOn(global, "clearInterval");
    const { unmount } = renderHook(() => useSystemMonitoring(true));
    
    unmount();
    expect(clearIntervalSpy).toHaveBeenCalled();
  });
});







