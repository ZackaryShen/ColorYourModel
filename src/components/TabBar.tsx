import { pendingEdits } from "../utils/pendingEdits";
import { useEffect, useRef, useState, type KeyboardEvent } from 'react';
import { useAppStore } from '../store/appStore';
import { useProjectTabs } from '../hooks/useProjectTabs';
import { DialogShell, dialogCancelStyle, dialogDangerStyle } from './DialogShell';
import { WorkspaceIcon } from './WorkspaceIcon';
import { useT } from '../i18n';

export function TabBar() {
  const t = useT();
  const tabs = useAppStore(s => s.tabs);
  const active = useAppStore(s => s.activeTabId);
  const dirty = useAppStore(s => s.paintDirty);
  const busy = useAppStore(s => s.importBusy || s.saveBusy || s.isLoading);
  const closing = useAppStore(s => s.pendingCloseTabId);
  const { switchTab, closeTab, renameTab } = useProjectTabs();
  const setClosing = (id: number | null) => useAppStore.setState({ pendingCloseTabId: id });
  const [editing, setEditing] = useState<number | null>(null);
  const [name, setName] = useState('');
  const strip = useRef<HTMLDivElement>(null);
  const focusAfterSwitch = useRef(false);

  useEffect(() => {
    const current = strip.current?.querySelector<HTMLButtonElement>('[aria-selected="true"]');
    if (!current || busy) return;
    current.scrollIntoView?.({ block: 'nearest', inline: 'nearest' });
    if (focusAfterSwitch.current) {
      current.focus({ preventScroll: true });
      focusAfterSwitch.current = false;
    }
  }, [active, busy]);

  function navigate(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    const last = tabs.length - 1;
    let next;
    switch (event.key) {
      case 'ArrowRight': next = index === last ? 0 : index + 1; break;
      case 'ArrowLeft': next = index === 0 ? last : index - 1; break;
      case 'Home': next = 0; break;
      case 'End': next = last; break;
      default: return;
    }
    event.preventDefault();
    event.stopPropagation();
    if (tabs[next].id !== active) {
      focusAfterSwitch.current = true;
      void switchTab(tabs[next].id);
    }
  }

  if (!tabs.length) return null;
  return <>
    <div ref={strip} role="tablist" aria-label={t('tabs.plates')} className="plate-tabs">
      {tabs.map((tab, index) => {
        const selected = tab.id === active;
        const unsaved = tab.dirty || (selected && dirty);
        return <div key={tab.id} className="plate-tab" data-active={selected}>
          {editing === tab.id ? (
            <input aria-label={t('tabs.name')} value={name} maxLength={128} autoFocus
              onChange={event => setName(event.target.value)}
              onBlur={event => {
                setEditing(null);
                const trimmed = name.trim();
                if (!event.currentTarget.dataset.cancelled && trimmed && trimmed !== tab.name) void renameTab(tab.id, trimmed);
              }}
              onKeyDown={event => {
                event.stopPropagation();
                if (event.nativeEvent.isComposing || event.keyCode === 229) return;
                if (event.key === 'Enter') event.currentTarget.blur();
                if (event.key === 'Escape') {
                  event.currentTarget.dataset.cancelled = 'true';
                  setEditing(null);
                }
              }} />
          ) : (
            <button className="cym-btn" role="tab" aria-selected={selected} tabIndex={selected ? 0 : -1}
              disabled={busy} title={tab.name} onKeyDown={event => navigate(event, index)}
              onClick={() => { if (!selected) void switchTab(tab.id); }}
              onDoubleClick={() => { setEditing(tab.id); setName(tab.name); }}>
              <WorkspaceIcon name="regions" size={14} />{tab.name}{unsaved ? ' •' : ''}
            </button>
          )}
          <button className="cym-btn" aria-label={`${t('tabs.close')} ${tab.name}`} disabled={busy}
            onClick={async () => {
              const pending = pendingEdits();
              if (pending) await pending;
              const state = useAppStore.getState();
              const latest = state.tabs.find(item => item.id === tab.id);
              if (!latest || state.importBusy || state.saveBusy || state.isLoading || state.pendingCloseTabId != null) return;
              if (latest.dirty || (state.activeTabId === tab.id && state.paintDirty)) setClosing(tab.id);
              else void closeTab(tab.id);
            }}>×</button>
        </div>;
      })}
    </div>
    {closing != null && <DialogShell title={t('tabs.closeTitle')} body={t('tabs.closeBody')} onCancel={() => setClosing(null)}>
      <button className="cym-btn" style={dialogCancelStyle} onClick={() => setClosing(null)}>{t('drop.replaceCancel')}</button>
      <button className="cym-btn" style={dialogDangerStyle} onClick={() => {
        setClosing(null);
        void closeTab(closing);
      }}>{t('tabs.discardClose')}</button>
    </DialogShell>}
  </>;
}
