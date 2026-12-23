import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { ArrowLeft, Link2, Loader2, ShieldAlert, Trash2 } from 'lucide-react';
import { Connection, oauthApi } from '../lib/oauthApi';

function formatDate(value?: string | null): string {
  if (!value) return '—';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}

export function Connections() {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const [connections, setConnections] = useState<Connection[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [revokingId, setRevokingId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  const load = async () => {
    setIsLoading(true);
    setError(null);
    try {
      const response = await oauthApi.listConnections();
      setConnections(response.connections);
    } catch (err: any) {
      setError(err.message || t('oauth.connections.loadFailed'));
    } finally {
      setIsLoading(false);
    }
  };

  useEffect(() => {
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const revoke = async (connection: Connection) => {
    if (!window.confirm(t('oauth.connections.revokeConfirm'))) return;
    setRevokingId(connection.id);
    setError(null);
    try {
      await oauthApi.revokeConnection(connection.id);
      setConnections((current) => current.filter((item) => item.id !== connection.id));
      setMessage(t('oauth.connections.revoked'));
    } catch (err: any) {
      setError(err.message || t('oauth.connections.loadFailed'));
    } finally {
      setRevokingId(null);
    }
  };

  return (
    <div className="min-h-screen w-full bg-slate-50 font-sans">
      <header className="sticky top-0 z-20 flex h-16 items-center border-b border-slate-200/50 bg-white/70 px-6 shadow-sm backdrop-blur-xl sm:px-8">
        <button
          onClick={() => navigate('/home')}
          className="flex items-center gap-2 text-xs font-bold text-slate-500 transition-colors hover:text-indigo-600"
        >
          <ArrowLeft className="h-4 w-4" />
          {t('oauth.connections.backHome')}
        </button>
      </header>

      <main className="mx-auto w-full max-w-4xl space-y-6 px-4 py-8 sm:px-6">
        <div className="flex items-start gap-3">
          <div className="flex h-11 w-11 items-center justify-center rounded-2xl border border-indigo-100 bg-indigo-50 text-indigo-600">
            <Link2 className="h-5 w-5" />
          </div>
          <div>
            <h1 className="text-2xl font-black tracking-tight text-slate-900">
              {t('oauth.connections.title')}
            </h1>
            <p className="mt-1 text-xs font-medium text-slate-500">
              {t('oauth.connections.subtitle')}
            </p>
          </div>
        </div>

        {error && (
          <div className="rounded-xl border border-rose-100 bg-rose-50 p-3 text-xs font-bold text-rose-600 shadow-inner">
            {error}
          </div>
        )}
        {message && (
          <div className="rounded-xl border border-emerald-100 bg-emerald-50 p-3 text-xs font-bold text-emerald-600 shadow-inner">
            {message}
          </div>
        )}

        {isLoading ? (
          <div className="flex items-center justify-center gap-3 rounded-3xl border border-slate-200 bg-white p-12 text-sm font-bold text-slate-500">
            <Loader2 className="h-4 w-4 animate-spin text-indigo-600" />
            {t('oauth.connections.title')}
          </div>
        ) : connections.length === 0 ? (
          <div className="space-y-2 rounded-3xl border border-slate-200 bg-white p-12 text-center">
            <ShieldAlert className="mx-auto h-8 w-8 text-slate-300" />
            <p className="text-sm font-extrabold text-slate-700">{t('oauth.connections.empty')}</p>
            <p className="text-xs font-medium text-slate-400">{t('oauth.connections.emptyHint')}</p>
          </div>
        ) : (
          <div className="space-y-4">
            {connections.map((connection) => (
              <section
                key={connection.id}
                className="space-y-4 rounded-3xl border border-slate-200/70 bg-white p-6 shadow-lg"
              >
                <div className="flex flex-wrap items-start justify-between gap-3 border-b border-slate-100 pb-4">
                  <div>
                    <h2 className="text-sm font-extrabold text-slate-900">{connection.clientName}</h2>
                    <p className="mt-1 font-mono text-[10px] text-slate-400">{connection.id}</p>
                  </div>
                  <button
                    onClick={() => void revoke(connection)}
                    disabled={revokingId === connection.id}
                    className="inline-flex items-center gap-1.5 rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-[11px] font-bold text-rose-600 transition-colors hover:bg-rose-100 disabled:opacity-50"
                  >
                    {revokingId === connection.id ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <Trash2 className="h-3.5 w-3.5" />
                    )}
                    {revokingId === connection.id
                      ? t('oauth.connections.revoking')
                      : t('oauth.connections.revoke')}
                  </button>
                </div>

                <div className="grid grid-cols-1 gap-3 text-xs sm:grid-cols-2">
                  <div className="rounded-2xl border border-slate-100 bg-slate-50 p-3">
                    <span className="text-[10px] font-black uppercase tracking-widest text-slate-400">
                      {t('oauth.connections.createdAt')}
                    </span>
                    <p className="mt-1 font-bold text-slate-700">{formatDate(connection.createdAt)}</p>
                  </div>
                  <div className="rounded-2xl border border-slate-100 bg-slate-50 p-3">
                    <span className="text-[10px] font-black uppercase tracking-widest text-slate-400">
                      {t('oauth.connections.lastUsedAt')}
                    </span>
                    <p className="mt-1 font-bold text-slate-700">{formatDate(connection.lastUsedAt)}</p>
                  </div>
                  <div className="rounded-2xl border border-slate-100 bg-slate-50 p-3 sm:col-span-2">
                    <span className="text-[10px] font-black uppercase tracking-widest text-slate-400">
                      {t('oauth.connections.resource')}
                    </span>
                    <p className="mt-1 break-all font-mono text-[11px] text-slate-600">
                      {connection.resource}
                    </p>
                  </div>
                </div>

                <div className="space-y-2">
                  <h3 className="text-[10px] font-black uppercase tracking-widest text-slate-400">
                    {t('oauth.connections.scopes')}
                  </h3>
                  <div className="flex flex-wrap gap-2">
                    {connection.scopes.map((scope) => (
                      <span
                        key={scope.scope}
                        title={scope.description}
                        className="rounded-full border border-indigo-100 bg-indigo-50 px-2.5 py-1 text-[10px] font-bold text-indigo-700"
                      >
                        {scope.title || scope.scope}
                      </span>
                    ))}
                  </div>
                </div>

                <div className="space-y-1">
                  <h3 className="text-[10px] font-black uppercase tracking-widest text-slate-400">
                    {t('oauth.connections.projects')}
                  </h3>
                  <p className="text-xs font-bold text-slate-700">
                    {connection.projectAccessMode === 'all'
                      ? t('oauth.connections.allProjects')
                      : `${t('oauth.connections.selectedProjects')}: ${
                          connection.projectIds.join(', ') || '—'
                        }`}
                  </p>
                </div>
              </section>
            ))}
          </div>
        )}
      </main>
    </div>
  );
}

export default Connections;
