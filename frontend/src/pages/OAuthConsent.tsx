import { useEffect, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { Check, Loader2, ShieldAlert, ShieldCheck, X } from 'lucide-react';
import { oauthApi, AuthorizationRequestDetails } from '../lib/oauthApi';

function parseParams(searchParams: URLSearchParams): Record<string, string | undefined> {
  const keys = [
    'client_id',
    'redirect_uri',
    'response_type',
    'scope',
    'state',
    'code_challenge',
    'code_challenge_method',
    'resource',
  ];
  return Object.fromEntries(keys.map((key) => [key, searchParams.get(key) ?? undefined]));
}

export function OAuthConsent() {
  const { t } = useTranslation();
  const [searchParams] = useSearchParams();
  const params = useMemo(() => parseParams(searchParams), [searchParams]);
  const [details, setDetails] = useState<AuthorizationRequestDetails | null>(null);
  const [selectedScopes, setSelectedScopes] = useState<string[]>([]);
  const [projectAccessMode, setProjectAccessMode] = useState<'all' | 'selected'>('all');
  const [selectedProjectIds, setSelectedProjectIds] = useState<string[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    setIsLoading(true);
    setError(null);
    oauthApi
      .getAuthorizationRequest(params)
      .then((data) => {
        if (cancelled) return;
        setDetails(data);
        setSelectedScopes(data.requestedScopes.map((scope) => scope.scope));
      })
      .catch((err: Error) => {
        if (!cancelled) setError(err.message || 'invalid_authorization_request');
      })
      .finally(() => {
        if (!cancelled) setIsLoading(false);
      });
    return () => {
      cancelled = true;
    };
    // 请求参数只在页面打开时读取一次；连接决定前不随重渲染重新发起。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const toggleScope = (scope: string) => {
    setSelectedScopes((current) =>
      current.includes(scope) ? current.filter((item) => item !== scope) : [...current, scope],
    );
  };

  const toggleProject = (projectId: string) => {
    setSelectedProjectIds((current) =>
      current.includes(projectId)
        ? current.filter((item) => item !== projectId)
        : [...current, projectId],
    );
  };

  const submit = async (decision: 'approve' | 'deny') => {
    if (!params.client_id || !params.redirect_uri || !params.code_challenge) {
      setError(t('oauth.consent.invalidDescription'));
      return;
    }
    setIsSubmitting(true);
    setError(null);
    try {
      const result = await oauthApi.decide({
        clientId: params.client_id,
        redirectUri: params.redirect_uri,
        responseType: params.response_type || 'code',
        scope: params.scope,
        state: params.state ?? null,
        codeChallenge: params.code_challenge,
        codeChallengeMethod: params.code_challenge_method || 'S256',
        resource: params.resource,
        decision,
        grantedScopes: decision === 'approve' ? selectedScopes : undefined,
        projectAccessMode,
        projectIds: projectAccessMode === 'selected' ? selectedProjectIds : [],
      });
      window.location.assign(result.redirectTo);
    } catch (err: any) {
      setError(err.message || String(err));
      setIsSubmitting(false);
    }
  };

  if (isLoading) {
    return (
      <div className="min-h-screen w-full bg-slate-50 flex items-center justify-center p-6">
        <div className="flex items-center gap-3 text-sm font-bold text-slate-600">
          <Loader2 className="h-4 w-4 animate-spin text-indigo-600" />
          {t('oauth.consent.loading')}
        </div>
      </div>
    );
  }

  if (!details) {
    return (
      <div className="min-h-screen w-full bg-slate-50 flex items-center justify-center p-6">
        <div className="max-w-md w-full rounded-3xl border border-rose-100 bg-white p-8 shadow-xl space-y-4 text-center">
          <ShieldAlert className="mx-auto h-10 w-10 text-rose-500" />
          <h1 className="text-lg font-black text-slate-900">{t('oauth.consent.invalidTitle')}</h1>
          <p className="text-xs text-slate-500 leading-relaxed">
            {error || t('oauth.consent.invalidDescription')}
          </p>
        </div>
      </div>
    );
  }

  return (
    <div className="min-h-screen w-full bg-slate-50 flex items-center justify-center p-4 sm:p-8 font-sans">
      <div className="max-w-2xl w-full rounded-3xl border border-slate-200/70 bg-white p-6 sm:p-8 shadow-2xl space-y-6">
        <div className="flex items-start gap-4 border-b border-slate-100 pb-5">
          <div className="flex h-12 w-12 shrink-0 items-center justify-center rounded-2xl border border-indigo-100 bg-indigo-50 text-indigo-600">
            <ShieldCheck className="h-6 w-6" />
          </div>
          <div className="space-y-1">
            <h1 className="text-xl font-black tracking-tight text-slate-900">
              {t('oauth.consent.title')}
            </h1>
            <p className="text-xs font-medium leading-relaxed text-slate-500">
              {t('oauth.consent.subtitle')}
            </p>
          </div>
        </div>

        <dl className="grid grid-cols-1 gap-3 text-xs sm:grid-cols-2">
          <div className="rounded-2xl border border-slate-100 bg-slate-50 p-4">
            <dt className="text-[10px] font-black uppercase tracking-widest text-slate-400">
              {t('oauth.consent.clientLabel')}
            </dt>
            <dd className="mt-1 break-words font-extrabold text-slate-800">{details.clientName}</dd>
          </div>
          <div className="rounded-2xl border border-slate-100 bg-slate-50 p-4">
            <dt className="text-[10px] font-black uppercase tracking-widest text-slate-400">
              {t('oauth.consent.redirectLabel')}
            </dt>
            <dd className="mt-1 break-all font-bold text-slate-700">{details.redirectHost}</dd>
          </div>
          <div className="rounded-2xl border border-slate-100 bg-slate-50 p-4 sm:col-span-2">
            <dt className="text-[10px] font-black uppercase tracking-widest text-slate-400">
              {t('oauth.consent.resourceLabel')}
            </dt>
            <dd className="mt-1 break-all font-bold text-slate-700">{details.resource}</dd>
          </div>
        </dl>

        <section className="space-y-3">
          <div>
            <h2 className="text-sm font-extrabold text-slate-800">{t('oauth.consent.scopesTitle')}</h2>
            <p className="mt-1 text-[11px] font-medium leading-relaxed text-slate-500">
              {t('oauth.consent.scopesDescription')}
            </p>
          </div>
          <div className="space-y-2">
            {details.requestedScopes.map((scope) => {
              const checked = selectedScopes.includes(scope.scope);
              return (
                <label
                  key={scope.scope}
                  className={`flex cursor-pointer items-start gap-3 rounded-2xl border p-3 transition-colors ${
                    checked
                      ? 'border-indigo-200 bg-indigo-50/60'
                      : 'border-slate-200 bg-white hover:bg-slate-50'
                  }`}
                >
                  <input
                    type="checkbox"
                    className="mt-0.5 h-4 w-4 accent-indigo-600"
                    checked={checked}
                    onChange={() => toggleScope(scope.scope)}
                  />
                  <span className="space-y-0.5">
                    <span className="block text-xs font-extrabold text-slate-800">
                      {scope.title || scope.scope}
                    </span>
                    <span className="block text-[11px] leading-relaxed text-slate-500">
                      {scope.description}
                    </span>
                    <span className="block font-mono text-[10px] text-slate-400">{scope.scope}</span>
                  </span>
                </label>
              );
            })}
          </div>
        </section>

        <section className="space-y-3">
          <h2 className="text-sm font-extrabold text-slate-800">{t('oauth.consent.projectsTitle')}</h2>
          <div className="space-y-2">
            <label className="flex cursor-pointer items-start gap-3 rounded-2xl border border-slate-200 p-3 hover:bg-slate-50">
              <input
                type="radio"
                className="mt-0.5 h-4 w-4 accent-indigo-600"
                checked={projectAccessMode === 'all'}
                onChange={() => setProjectAccessMode('all')}
              />
              <span className="text-xs font-bold text-slate-700">{t('oauth.consent.projectsAll')}</span>
            </label>
            <label className="flex cursor-pointer items-start gap-3 rounded-2xl border border-slate-200 p-3 hover:bg-slate-50">
              <input
                type="radio"
                className="mt-0.5 h-4 w-4 accent-indigo-600"
                checked={projectAccessMode === 'selected'}
                onChange={() => setProjectAccessMode('selected')}
              />
              <span className="space-y-2">
                <span className="block text-xs font-bold text-slate-700">
                  {t('oauth.consent.projectsSelected')}
                </span>
                {projectAccessMode === 'selected' && (
                  <span className="block space-y-1.5">
                    {details.projects.length === 0 ? (
                      <span className="block text-[11px] text-slate-400">
                        {t('oauth.consent.noProjects')}
                      </span>
                    ) : (
                      details.projects.map((project) => (
                        <label
                          key={project.projectId}
                          className="flex cursor-pointer items-center gap-2 text-[11px] font-semibold text-slate-600"
                        >
                          <input
                            type="checkbox"
                            className="h-3.5 w-3.5 accent-indigo-600"
                            checked={selectedProjectIds.includes(project.projectId)}
                            onChange={() => toggleProject(project.projectId)}
                          />
                          {project.name}
                        </label>
                      ))
                    )}
                  </span>
                )}
              </span>
            </label>
          </div>
          {details.allowProjectCreation && (
            <p className="rounded-2xl border border-amber-100 bg-amber-50 p-3 text-[11px] font-medium leading-relaxed text-amber-800">
              {t('oauth.consent.projectCreationNote')}
            </p>
          )}
        </section>

        {error && (
          <p className="rounded-2xl border border-rose-100 bg-rose-50 p-3 text-xs font-bold text-rose-600">
            {t('oauth.consent.error', { error })}
          </p>
        )}

        <div className="flex flex-col-reverse gap-3 border-t border-slate-100 pt-5 sm:flex-row sm:justify-end">
          <button
            type="button"
            disabled={isSubmitting}
            onClick={() => void submit('deny')}
            className="inline-flex items-center justify-center gap-2 rounded-xl border border-slate-200 bg-white px-4 py-2.5 text-xs font-bold text-slate-600 transition-colors hover:bg-slate-50 disabled:opacity-50"
          >
            <X className="h-3.5 w-3.5" />
            {isSubmitting ? t('oauth.consent.denying') : t('oauth.consent.deny')}
          </button>
          <button
            type="button"
            disabled={isSubmitting}
            onClick={() => void submit('approve')}
            className="inline-flex items-center justify-center gap-2 rounded-xl bg-indigo-600 px-5 py-2.5 text-xs font-bold text-white shadow-md transition-colors hover:bg-indigo-700 disabled:opacity-60"
          >
            {isSubmitting ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Check className="h-3.5 w-3.5" />
            )}
            {isSubmitting ? t('oauth.consent.approving') : t('oauth.consent.approve')}
          </button>
        </div>
      </div>
    </div>
  );
}

export default OAuthConsent;
