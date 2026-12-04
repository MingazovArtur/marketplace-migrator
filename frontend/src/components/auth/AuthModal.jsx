import React, { useState, useEffect } from 'react';
import { Link } from 'react-router-dom';
import Button from '../common/Button';
import { api } from '../../api';
import Icon from '../icons';
import { TOKEN_STORAGE_KEY } from '../../hooks/usePublicPreview';

/* ✅ Коммит 5 (claim wiring): AuthModal знает о переносе товаров из демо.
 * claimToken приходит из props (гейт/эффект ?claim=) или читается из
 * sessionStorage mm_pub_token — если пользователь регистрируется с живой
 * демо-сессией, показываем подсказку «товары перенесём автоматически».
 * Сам перенос делает эффект в App.jsx после успешного входа. */
const AuthModal = ({ isOpen, initialTab = 'login', onClose, onLogin, claimToken = null }) => {
  const [tab, setTab] = useState(initialTab);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [agree, setAgree] = useState(false);
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [regEmail, setRegEmail] = useState('');
  const [regUsername, setRegUsername] = useState('');
  const [regPassword, setRegPassword] = useState('');
  const [pendingClaim, setPendingClaim] = useState(null);

  useEffect(() => {
    if (isOpen) {
      setTab(initialTab);
      setError('');
      setAgree(false);
      setUsername('');
      setPassword('');
      setRegEmail('');
      setRegUsername('');
      setRegPassword('');
      // Коммит 5: живая демо-сессия → после входа перенесём её товары
      let stored = claimToken;
      if (!stored) {
        try {
          stored = sessionStorage.getItem(TOKEN_STORAGE_KEY);
        } catch {
          stored = null;
        }
      }
      setPendingClaim(stored);
    }
  }, [isOpen, initialTab, claimToken]);

  if (!isOpen) return null;

  const submitLogin = async (e) => {
    e.preventDefault();
    setLoading(true);
    setError('');

    try {
      const data = await api.login({ username: username.trim(), password });

      onLogin(data.access_token);
      onClose();
    } catch (err) {
      setError(err.message || 'Неверный логин или пароль');
    } finally {
      setLoading(false);
    }
  };

  /* Демо-вход: общий аккаунт с подложенными товарами — оценить
   * интерфейс до регистрации. */
  const submitDemo = async () => {
    setLoading(true);
    setError('');

    try {
      const data = await api.demoLogin();
      onLogin(data.access_token);
      onClose();
    } catch (err) {
      setError(err.message || 'Демо-вход недоступен, попробуйте позже');
    } finally {
      setLoading(false);
    }
  };

  const submitRegister = async (e) => {
    e.preventDefault();
    setLoading(true);
    setError('');

    // Валидация на клиенте
    if (!regEmail || !regEmail.includes('@')) {
      setError('Введите корректный email');
      setLoading(false);
      return;
    }
    if (!regUsername || regUsername.length < 3) {
      setError('Логин должен содержать минимум 3 символа');
      setLoading(false);
      return;
    }
    if (!regPassword || regPassword.length < 6) {
      setError('Пароль должен содержать минимум 6 символов');
      setLoading(false);
      return;
    }
    if (!agree) {
      setError('Необходимо принять условия оферты и политику конфиденциальности');
      setLoading(false);
      return;
    }

    try {
      await api.register({
        email: regEmail.trim(),
        username: regUsername.trim(),
        password: regPassword,
        consent: agree,
      });

      const data = await api.login({ username: regUsername.trim(), password: regPassword });
      onLogin(data.access_token);
      onClose();
    } catch (err) {
      setError(err.message || 'Ошибка регистрации');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal modal-auth" onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          {/* ✅ Иконка вместо эмодзи — фирменная, в акцентном цвете */}
          <h2 className="modal-title">
            <span style={{ color: 'var(--accent-primary)', display: 'inline-flex' }}>
              <Icon name={tab === 'login' ? 'lock' : 'user-plus'} size={24} />
            </span>
            {tab === 'login' ? 'Вход' : 'Регистрация'}
          </h2>
          <button type="button" className="close-btn" onClick={onClose} title="Закрыть">
            <Icon name="close" size={16} />
          </button>
        </div>

        <div className="import-method-toggle" style={{ marginBottom: '1rem' }}>
          <button
            className={`toggle-btn ${tab === 'login' ? 'active' : ''}`}
            onClick={() => setTab('login')}
          >
            Вход
          </button>
          <button
            className={`toggle-btn ${tab === 'register' ? 'active' : ''}`}
            onClick={() => setTab('register')}
          >
            Регистрация
          </button>
        </div>

        {pendingClaim && (
          <div className="alert alert-info" style={{ marginBottom: '1rem' }}>
            <div>
              Мы сохранили ваше демо — после входа товары из него автоматически попадут в
              аккаунт (бесплатно, без карты).
            </div>
          </div>
        )}

        {error && (
          <div className="alert alert-error" style={{ marginBottom: '1rem' }}>
            <div>{error}</div>
          </div>
        )}

        {tab === 'login' ? (
          <form onSubmit={submitLogin}>
            <label className="form-label">Логин</label>
            <input
              className="form-input"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              placeholder="Ваш логин"
              required
              autoComplete="username"
            />
            <label className="form-label">Пароль</label>
            <input
              className="form-input"
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="••••••••"
              required
              autoComplete="current-password"
            />
            <div style={{ textAlign: 'right', margin: '0.5rem 0 0.75rem' }}>
              <Link
                to="/forgot-password"
                onClick={onClose}
                style={{
                  color: 'var(--accent-primary)',
                  fontSize: '0.85rem',
                  textDecoration: 'none',
                }}
              >
                Забыли пароль?
              </Link>
            </div>
            <div className="modal-actions">
              <Button type="submit" disabled={loading} loading={loading}>
                Войти
              </Button>
            </div>

            {/* Демо-вход: снизить барьер первого захода — попробовать
                интерфейс можно без регистрации */}
            <div
              style={{
                textAlign: 'center',
                margin: '0.25rem 0 0.5rem',
                fontSize: '0.8rem',
                color: 'var(--text-muted)',
              }}
            >
              или
            </div>
            <div className="modal-actions">
              <Button
                type="button"
                variant="outline"
                disabled={loading}
                loading={loading}
                onClick={submitDemo}
              >
                Попробовать демо без регистрации
              </Button>
            </div>
          </form>
        ) : (
          <form onSubmit={submitRegister}>
            <label className="form-label">Email</label>
            <input
              className="form-input"
              type="email"
              value={regEmail}
              onChange={(e) => setRegEmail(e.target.value)}
              placeholder="you@mail.ru"
              required
              autoComplete="email"
            />
            <label className="form-label">Логин</label>
            <input
              className="form-input"
              value={regUsername}
              onChange={(e) => setRegUsername(e.target.value)}
              placeholder="Придумайте логин"
              required
              autoComplete="username"
            />
            <label className="form-label">Пароль</label>
            <input
              className="form-input"
              type="password"
              value={regPassword}
              onChange={(e) => setRegPassword(e.target.value)}
              placeholder="Минимум 6 символов"
              required
              autoComplete="new-password"
            />

            {/* Checkbox согласия */}
            <label
              className="bulk-check"
              style={{
                margin: '0.75rem 0',
                fontWeight: 400,
                display: 'flex',
                alignItems: 'flex-start',
                gap: '0.5rem',
              }}
            >
              <input
                type="checkbox"
                checked={agree}
                onChange={(e) => setAgree(e.target.checked)}
                style={{ marginTop: '3px' }}
              />
              <span
                style={{ fontSize: '0.85rem', color: 'var(--text-secondary)', lineHeight: 1.4 }}
              >
                {/* Коммит 6: legal-страницы статические (корень сайта) — обычные
                 * <a> вместо <Link>: в проде nginx отдаёт /privacy из dist-seo,
                 * в dev vite-фолбэк рендерит SPA-роут Legal.jsx */}
                Я принимаю{' '}
                <a
                  href="/terms"
                  target="_blank"
                  rel="noopener noreferrer"
                  style={{ color: 'var(--accent-primary)' }}
                >
                  условия оферты
                </a>{' '}
                и{' '}
                <a
                  href="/privacy"
                  target="_blank"
                  rel="noopener noreferrer"
                  style={{ color: 'var(--accent-primary)' }}
                >
                  политику конфиденциальности
                </a>
              </span>
            </label>

            <div className="modal-actions">
              <Button type="submit" disabled={loading || !agree} loading={loading}>
                Создать аккаунт
              </Button>
            </div>
          </form>
        )}
      </div>
    </div>
  );
};

export default AuthModal;
