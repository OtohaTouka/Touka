import { beforeEach, describe, expect, it } from "vitest";
import { effortOf, MAX_REMEMBERED, rememberEffort } from "../effort";

beforeEach(() => window.localStorage.clear());

describe("每段對話的思考強度", () => {
  it("記得住、分得開、改得回預設", () => {
    rememberEffort("a", "high");
    rememberEffort("b", "low");
    expect([effortOf("a"), effortOf("b"), effortOf("c")]).toEqual(["high", "low", undefined]);
    rememberEffort("a");
    expect([effortOf("a"), effortOf("b")]).toEqual([undefined, "low"]);
  });

  it("太多時忘掉最舊的", () => {
    for (let n = 0; n <= MAX_REMEMBERED; n++) rememberEffort(`s${n}`, "max");
    expect([effortOf("s0"), effortOf("s1"), effortOf(`s${MAX_REMEMBERED}`)]).toEqual([undefined, "max", "max"]);
  });

  it("存壞了就當沒選", () => {
    window.localStorage.setItem("touka_effort", "null");
    expect(effortOf("a")).toBeUndefined();
  });
});
