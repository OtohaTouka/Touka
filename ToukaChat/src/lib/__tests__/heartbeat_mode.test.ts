import { describe, it, expect } from 'vitest';
import { heartbeatMode, wakesAtHome } from '../heartbeat_mode';

describe('heartbeatMode（ADR-0246：和後端心跳對應一致）', () => {
  it('safe→Auto、full→YOLO', () => {
    expect(heartbeatMode('safe')).toBe('Auto');
    expect(heartbeatMode('full')).toBe('YOLO');
  });

  it.each([undefined, null, '', 'readonly', 'Safe', 'constructor', 'toString'])('看不懂的值 %s 一律 Manual', value => {
    expect(heartbeatMode(value)).toBe('Manual');
  });
});

describe('wakesAtHome（和後端 _wants_home 一致）', () => {
  it.each([
    ['home', 'home', true], ['home', 'talk-1', true], ['independent', 'home', true],
    ['independent', 'talk-1', false], ['independent', '', false], ['pulse', 'talk-1', false],
  ])('%s／%s → %s', (session_mode, session_id, home) => {
    expect(wakesAtHome({ session_mode, session_id })).toBe(home);
  });
});
