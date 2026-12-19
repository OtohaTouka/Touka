/**
 * 家對話的形象（ADR-0351 PR 4）：另外放、不參與編號、重新擷取不會洗掉；新出現時選它，
 * 回覆結束指定的成品出現時改選那個。用真的 store。
 */
import { beforeEach, describe, expect, it } from 'vitest';
import { useArtifacts, type Artifact } from '@/hooks/useArtifacts';
import { AVATAR_ARTIFACT_ID, avatarNodeId } from '@/lib/avatar/avatarFrame';

const avatar = (version: string, sessionId = 'home'): Artifact => ({
  id: AVATAR_ARTIFACT_ID, title: '形象', type: 'react', content: `export default () => '${version}';`,
  nodeId: avatarNodeId(version, 1), sessionId,
});
const reply = (label: string) => ({ title: label, type: 'web' as const, content: `<p>${label}</p>`, nodeId: label, sessionId: 'home' });
const state = () => useArtifacts.getState();

beforeEach(() => state().clearArtifacts(true));

describe('形象欄位', () => {
  it('新出現時選它；不在成品清單裡', () => {
    state().loadArtifacts([reply('a1')]);
    state().setAvatar(avatar('v1'));
    expect(state().currentArtifactId).toBe(AVATAR_ARTIFACT_ID);
    expect(state().artifacts.map((a) => a.title)).toEqual(['a1']);
  });

  it('重新擷取不洗掉，選著形象就照樣選著', () => {
    state().setAvatar(avatar('v1'));
    state().loadArtifacts([reply('a1'), reply('a2')]);
    expect(state().avatar?.nodeId).toBe(avatarNodeId('v1', 1));
    expect(state().currentArtifactId).toBe(AVATAR_ARTIFACT_ID);
  });

  it('回覆結束指定的成品出現了才改選它；還沒出現時照樣選著形象', () => {
    state().setAvatar(avatar('v1'));
    state().selectWhenLoaded({ type: 'web', content: '<p>a2</p>', nodeId: 'a2' });
    state().loadArtifacts([reply('a1')]);
    expect(state().currentArtifactId).toBe(AVATAR_ARTIFACT_ID);
    state().loadArtifacts([reply('a1'), reply('a2')]);
    expect(state().artifacts.find((a) => a.id === state().currentArtifactId)?.title).toBe('a2');
  });

  it('換版本時：選著就照樣選著，沒選著就不搶', () => {
    state().setAvatar(avatar('v1'));
    state().setAvatar(avatar('v2'));
    expect(state().currentArtifactId).toBe(AVATAR_ARTIFACT_ID);
    expect(state().avatar?.nodeId).toBe(avatarNodeId('v2', 1));
    state().loadArtifacts([reply('a1')]);
    state().setCurrentArtifact(state().artifacts[0].id);
    state().setAvatar(avatar('v3'));
    expect(state().currentArtifactId).toBe(state().artifacts[0].id);
  });

  it('換到另一段對話的形象時選它', () => {
    state().loadArtifacts([reply('a1')]);
    state().setAvatar(avatar('v1', 'home'));
    state().setCurrentArtifact(state().artifacts[0].id);
    state().setAvatar(avatar('v1', 'home2'));
    expect(state().currentArtifactId).toBe(AVATAR_ARTIFACT_ID);
  });

  it('清掉形象時，選著它就改選最新的成品', () => {
    state().loadArtifacts([reply('a1'), reply('a2')]);
    state().setAvatar(avatar('v1'));
    state().setAvatar(null);
    expect(state().avatar).toBeNull();
    expect(state().artifacts.find((a) => a.id === state().currentArtifactId)?.title).toBe('a2');
  });

  it('一般的清空留著形象；換帳號、換後端的清空連形象一起清', () => {
    state().setAvatar(avatar('v1'));
    state().clearArtifacts();
    expect(state().avatar).not.toBeNull();
    expect(state().currentArtifactId).toBe(AVATAR_ARTIFACT_ID);
    state().clearArtifacts(true);
    expect(state().avatar).toBeNull();
    expect(state().currentArtifactId).toBeNull();
  });
});
