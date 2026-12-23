import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { AlertCircle, UserRoundCog, X } from 'lucide-react';
import { workspaceApi } from '@/lib/api';
import { BranchSummary } from '@/core/versionControl';
import { useModalDialog } from '@/lib/useModalDialog';

interface TransferBranchDialogProps {
  projectId: string;
  branch: BranchSummary | null;
  open: boolean;
  onClose: () => void;
  onTransferred: (branch: BranchSummary) => void;
}

const TRANSFERABLE_ROLES = new Set(['owner', 'admin', 'editor']);

export function TransferBranchDialog({
  projectId,
  branch,
  open,
  onClose,
  onTransferred,
}: TransferBranchDialogProps) {
  const { t } = useTranslation();
  const [members, setMembers] = useState<{ userId: number; email: string; role: string }[]>([]);
  const [selectedUserId, setSelectedUserId] = useState<string>('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const dialogRef = useRef<HTMLDivElement>(null);
  useModalDialog(open, onClose, dialogRef);

  useEffect(() => {
    if (!open) return;
    setSelectedUserId('');
    setError(null);
    setLoading(false);
    let cancelled = false;
    void (async () => {
      try {
        const list = await workspaceApi.listProjectMembers(projectId);
        if (cancelled) return;
        setMembers(
          (list || []).filter(
            (member) => TRANSFERABLE_ROLES.has(member.role) && member.status === 'active'
          )
        );
      } catch (err) {
        if (cancelled) return;
        setError(err instanceof Error ? err.message : t('versionControl.repository.transferFailed'));
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [open, projectId, t]);

  if (!open || !branch) return null;

  const handleSubmit = async (event: React.FormEvent) => {
    event.preventDefault();
    const responsibleUserId = Number(selectedUserId);
    if (!responsibleUserId) return;
    setLoading(true);
    setError(null);
    try {
      const updated = await workspaceApi.transferBranchResponsibility(
        projectId,
        branch.public_id,
        responsibleUserId
      );
      onTransferred(updated);
      onClose();
    } catch (err: any) {
      const detail = err?.response?.data?.detail;
      setError(
        typeof detail === 'string'
          ? detail
          : err?.message || t('versionControl.repository.transferFailed')
      );
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 backdrop-blur-xs p-4 animate-in fade-in duration-150">
      <div
        ref={dialogRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby="transfer-branch-title"
        className="w-full max-w-lg rounded-2xl border border-slate-200 bg-white p-6 shadow-2xl space-y-5"
      >
        <div className="flex items-center justify-between border-b border-slate-100 pb-3">
          <div className="flex items-center gap-2">
            <div className="flex h-8 w-8 items-center justify-center rounded-xl bg-indigo-50 text-indigo-600 border border-indigo-200">
              <UserRoundCog className="h-4 w-4" />
            </div>
            <div>
              <h2 id="transfer-branch-title" className="text-base font-black text-slate-900">
                {t('versionControl.repository.transferDialogTitle')}
              </h2>
              <p className="text-xs text-slate-400 font-medium font-mono">{branch.name}</p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close"
            className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-100 hover:text-slate-600 transition-colors cursor-pointer"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="rounded-xl border border-indigo-100 bg-indigo-50/60 p-3.5 text-xs text-indigo-900 leading-relaxed flex items-start gap-2.5">
          <AlertCircle className="h-4 w-4 text-indigo-600 shrink-0 mt-0.5" />
          <div>{t('versionControl.repository.transferDialogDesc')}</div>
        </div>

        <form onSubmit={handleSubmit} className="space-y-4">
          <div>
            <label className="block text-xs font-bold text-slate-700 mb-1" htmlFor="transfer-branch-member">
              {t('versionControl.repository.transferMemberLabel')}
            </label>
            <select
              id="transfer-branch-member"
              value={selectedUserId}
              onChange={(event) => setSelectedUserId(event.target.value)}
              required
              className="w-full rounded-xl border border-slate-200 px-3 py-2 text-xs text-slate-800 focus:border-indigo-500 focus:outline-none focus:ring-2 focus:ring-indigo-100"
            >
              <option value="">{t('versionControl.repository.transferSelectPlaceholder')}</option>
              {members.map((member) => (
                <option key={member.userId} value={member.userId}>
                  {member.email} · {member.role}
                </option>
              ))}
            </select>
          </div>

          {error && (
            <div className="rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-700 font-medium">
              {error}
            </div>
          )}

          <div className="flex justify-end gap-2 pt-2 border-t border-slate-100">
            <button
              type="button"
              onClick={onClose}
              disabled={loading}
              className="rounded-xl border border-slate-200 px-4 py-2 text-xs font-bold text-slate-600 hover:bg-slate-50 transition-colors cursor-pointer"
            >
              {t('common.cancel')}
            </button>
            <button
              type="submit"
              disabled={loading || !selectedUserId}
              className="inline-flex items-center gap-1.5 rounded-xl bg-indigo-600 px-4 py-2 text-xs font-bold text-white hover:bg-indigo-700 transition-colors shadow-sm disabled:opacity-50 cursor-pointer"
            >
              <UserRoundCog className="h-3.5 w-3.5" />
              {t('versionControl.repository.transferConfirm')}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
