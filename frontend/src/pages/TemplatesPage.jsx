import React, { useState, useEffect, useCallback, useRef } from 'react';
import Button from '../components/common/Button';
import Icon from '../components/icons';
import { api } from '../api';

const PLATFORM_OPTIONS = [
  { id: 'yandex', name: 'Яндекс Маркет', color: '#fc3f1d', badge: 'ЯМ' },
  { id: 'ozon', name: 'Ozon', color: '#005bff', badge: 'Ozon' },
  { id: 'wildberries', name: 'Wildberries', color: '#cb11ab', badge: 'WB' },
  { id: 'magnit', name: 'Магнит Маркет', color: '#e31235', badge: 'ММ' },
  { id: 'megamarket', name: 'Мегамаркет', color: '#8b3ffd', badge: 'СММ' },
  { id: 'holodilnik', name: 'Холодильник.ру', color: '#0072bc', badge: 'ХЛ' },
  { id: 'aliexpress', name: 'AliExpress', color: '#ff4747', badge: 'AE' },
];

const PLATFORM_INSTRUCTIONS = {
  yandex: [
    'В кабинете Яндекс Маркета откройте «Товары → Каталог → Загрузить товары».',
    'Нажмите кнопку «Скачать шаблон» (шаг 1 в окне загрузки файла).',
    'Выберите площадку «Яндекс Маркет» ниже и загрузите скачанный .xlsx файл.',
    'Поле категории можно оставить «Универсальный (все категории)» — при выгрузке система сама удалит строку-пример («Дрель Makita») и подставит ваши товары в оригинальные столбцы.',
  ],
  ozon: [
    'В кабинете Ozon: «Товары и цены» → «Загрузить товары по XLSX» → шаг 1 «Выберите категорию и тип».',
    'Выберите категорию (например, «Одежда > Аксессуары > Панама») и скачайте шаблон.',
    'Укажите категорию в формате «Родитель / Тип» (или оставьте «Универсальный», если используете один базовый шаблон).',
    'Загрузите файл ниже — он станет общим эталоном для всех пользователей системы.',
  ],
  wildberries: [
    'В кабинете WB Партнёры перейдите в «Товары → Карточки товаров → Добавить → Много товаров».',
    'Выберите нужную категорию (предмет) и скачайте шаблон Excel.',
    'Загрузите полученный .xlsx файл ниже, выбрав площадку «Wildberries».',
  ],
  magnit: [
    'В кабинете Магнит Маркет перейдите в раздел управления ассортиментом и скачайте XLSX-шаблон.',
    'Загрузите файл ниже, выбрав площадку «Магнит Маркет».',
  ],
  megamarket: [
    'В личном кабинете Мегамаркета перейдите в раздел «Товары и цены → Создание карточек товаров» и нажмите «Создать несколько».',
    'Выберите нужную категорию товаров и нажмите «Скачать шаблон» (.xlsx).',
    'Загрузите скачанный шаблон ниже, выбрав площадку «Мегамаркет» — при выгрузке система сохранит всю структуру и автоматически заполнит обязательные колонки.',
  ],
  holodilnik: [
    'В личном кабинете поставщика Холодильник.ру перейдите в раздел загрузки прайс-листов и каталога.',
    'Скачайте эталонный XLSX-шаблон карточек товаров.',
    'Загрузите файл ниже, выбрав площадку «Холодильник.ру».',
  ],
  aliexpress: [
    'В личном кабинете AliExpress выберите в главном меню «Товары → Массовые операции Excel» и нажмите «Загрузить».',
    'В поисковом поле формы «Загрузка товаров» введите категорию, выберите её из списка и нажмите «Скачать».',
    'Загрузите полученный .xlsx файл ниже, выбрав площадку «AliExpress» — система сохранит метаданные шаблона, развернёт вариации (SPU/SKU) и заполнит блок «Произвольные характеристики продавца».',
  ],
};

const UNIVERSAL_LABEL = 'Универсальный (все категории)';

const formatDate = (iso) => {
  if (!iso) return '—';
  try {
    return new Date(iso).toLocaleString('ru-RU', {
      day: '2-digit',
      month: '2-digit',
      year: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
    });
  } catch {
    return iso;
  }
};

const TemplatesPage = ({ onNotify, user }) => {
  const [selectedPlatform, setSelectedPlatform] = useState('yandex');
  const [filterPlatform, setFilterPlatform] = useState('all');
  const [categoryName, setCategoryName] = useState(UNIVERSAL_LABEL);
  const [file, setFile] = useState(null);
  const [templates, setTemplates] = useState([]);
  const [specNames, setSpecNames] = useState([]);
  const [loading, setLoading] = useState(false);
  const [uploading, setUploading] = useState(false);
  const fileInputRef = useRef(null);

  // R58 «Мои шаблоны»: личные шаблоны пользователя (приоритетнее общих эталонов)
  const [myCategoryName, setMyCategoryName] = useState(UNIVERSAL_LABEL);
  const [myFile, setMyFile] = useState(null);
  const [myTemplates, setMyTemplates] = useState([]);
  const [myStatus, setMyStatus] = useState(null);
  const [uploadingMy, setUploadingMy] = useState(false);
  const myFileInputRef = useRef(null);
  const isAdmin = user?.role === 'admin';

  const notify = useCallback(
    (msg) => {
      if (onNotify) onNotify(msg);
    },
    [onNotify]
  );

  const loadTemplates = useCallback(async () => {
    setLoading(true);
    try {
      const data = await api.listOzonTemplatesMeta();
      setTemplates(data?.templates || []);
    } catch (e) {
      notify('❌ ' + e.message);
    } finally {
      setLoading(false);
    }
  }, [notify]);

  const loadSpecNames = useCallback(async (pl) => {
    try {
      const names = await api.getSpecNames(pl);
      setSpecNames(Array.isArray(names) ? names : []);
    } catch {
      setSpecNames([]);
    }
  }, []);

  useEffect(() => {
    loadTemplates();
  }, [loadTemplates]);

  useEffect(() => {
    loadSpecNames(selectedPlatform);
    if (selectedPlatform !== 'ozon') {
      setCategoryName(UNIVERSAL_LABEL);
    }
  }, [selectedPlatform, loadSpecNames]);

  // R58: личные шаблоны — листинг и статус-подсказка (какой шаблон сработает
  // при выгрузке). Статус обновляется при смене площадки/категории — лёгкий GET.
  const loadMyTemplates = useCallback(async () => {
    try {
      const data = await api.listMyTemplates();
      setMyTemplates(data?.templates || []);
    } catch {
      setMyTemplates([]);
    }
  }, []);

  const loadMyStatus = useCallback(async () => {
    try {
      setMyStatus(
        await api.getMyTemplateStatus(myCategoryName || UNIVERSAL_LABEL, selectedPlatform)
      );
    } catch {
      setMyStatus(null);
    }
  }, [myCategoryName, selectedPlatform]);

  useEffect(() => {
    loadMyTemplates();
  }, [loadMyTemplates]);

  useEffect(() => {
    loadMyStatus();
  }, [loadMyStatus]);

  const handleFileChange = (e) => {
    const picked = e.target.files?.[0] || null;
    setFile(picked);
    if (!picked) return;

    // Если имя файла вида ozon_Родитель_Тип.xlsx — подсказываем категорию автоматически
    const base = picked.name.replace(/\.xlsx$/i, '');
    const m = base.match(
      /^(ozon|yandex|wb|wildberries|magnit|megamarket|holodilnik|aliexpress)[_-](.+)$/i
    );
    if (m && m[2]) {
      const parts = m[2].split('_').filter(Boolean);
      if (parts.length >= 2 && selectedPlatform === 'ozon') {
        setCategoryName(`${parts[0]} / ${parts.slice(1).join(' ')}`);
      }
    }
  };

  const handleUpload = async (e) => {
    e.preventDefault();
    if (!file) {
      notify('❌ Выберите файл шаблона (.xlsx)');
      return;
    }
    const finalCat = (categoryName || '').trim() || UNIVERSAL_LABEL;
    setUploading(true);
    try {
      const res = await api.uploadOzonTemplate(finalCat, file, selectedPlatform);
      notify(`✅ ${res.message || 'Эталонный шаблон сохранён'}`);
      setFile(null);
      if (fileInputRef.current) fileInputRef.current.value = '';
      await loadTemplates();
    } catch (err) {
      notify('❌ ' + err.message);
    } finally {
      setUploading(false);
    }
  };

  const handleDownload = async (tpl) => {
    try {
      await api.downloadOzonTemplate(tpl.category_name, tpl.platform || 'ozon');
    } catch (e) {
      notify('❌ ' + e.message);
    }
  };

  const handleDelete = async (tpl) => {
    try {
      await api.deleteOzonTemplate(tpl.category_name, tpl.platform || 'ozon');
      notify(`✅ Эталон «${tpl.category_name}» (${tpl.platform || 'ozon'}) удалён`);
      await loadTemplates();
    } catch (e) {
      notify('❌ ' + e.message);
    }
  };

  // R58: личные шаблоны — те же сценарии, что у эталонов, но в собственном scope
  const handleMyUpload = async (e) => {
    e.preventDefault();
    if (!myFile) {
      notify('❌ Выберите файл шаблона (.xlsx)');
      return;
    }
    const finalCat = (myCategoryName || '').trim() || UNIVERSAL_LABEL;
    setUploadingMy(true);
    try {
      const res = await api.uploadMyTemplate(finalCat, myFile, selectedPlatform);
      notify(`✅ ${res.message || 'Личный шаблон сохранён'}`);
      setMyFile(null);
      if (myFileInputRef.current) myFileInputRef.current.value = '';
      await loadMyTemplates();
      await loadMyStatus();
    } catch (err) {
      // 409 от дедупа (по наполнению/названию) приходит понятным текстом
      notify('❌ ' + err.message);
    } finally {
      setUploadingMy(false);
    }
  };

  const handleMyDownload = async (tpl) => {
    try {
      await api.downloadMyTemplate(tpl.category_name, tpl.platform || 'ozon');
    } catch (e) {
      notify('❌ ' + e.message);
    }
  };

  const handleMyDelete = async (tpl) => {
    try {
      await api.deleteMyTemplate(tpl.category_name, tpl.platform || 'ozon');
      notify(`✅ Личный шаблон «${tpl.category_name}» (${tpl.platform || 'ozon'}) удалён`);
      await loadMyTemplates();
      await loadMyStatus();
    } catch (e) {
      notify('❌ ' + e.message);
    }
  };

  const visibleTemplates =
    filterPlatform === 'all'
      ? templates
      : templates.filter((t) => (t.platform || 'ozon') === filterPlatform);

  const currentPlatformMeta =
    PLATFORM_OPTIONS.find((p) => p.id === selectedPlatform) || PLATFORM_OPTIONS[0];

  return (
    <div className="view-content">
      <header className="header">
        <div>
          <h1 className="header-title">Шаблоны площадок</h1>
          <p className="header-subtitle">
            Эталонные XLSX-шаблоны Яндекс Маркета, Ozon, Wildberries, Магнит Маркета, Мегамаркета,
            Холодильник.ру и AliExpress: выгрузка 1:1 с кабинетом площадки
          </p>
        </div>
        <div className="header-actions">
          <Button variant="secondary" onClick={loadTemplates} disabled={loading}>
            <Icon name="refresh" size={16} /> Обновить
          </Button>
        </div>
      </header>

      {/* 1. Выбор площадки */}
      <div className="card" style={{ marginBottom: '1.25rem' }}>
        <h3 style={{ marginBottom: '0.75rem', fontSize: '1.05rem' }}>
          1. Выберите площадку, с которой скачан шаблон
        </h3>
        <div className="platform-selector" style={{ margin: '0.5rem 0 1rem' }}>
          {PLATFORM_OPTIONS.map((p) => {
            const countForPlatform = templates.filter(
              (t) => (t.platform || 'ozon') === p.id
            ).length;
            return (
              <button
                key={p.id}
                type="button"
                className={`platform-btn ${selectedPlatform === p.id ? 'platform-btn-active' : ''}`}
                onClick={() => setSelectedPlatform(p.id)}
              >
                <div
                  className="platform-logo"
                  style={{
                    backgroundColor: selectedPlatform === p.id ? p.color : 'var(--bg-tertiary)',
                    color: selectedPlatform === p.id ? '#fff' : 'var(--text-muted)',
                    fontSize: '0.9rem',
                  }}
                >
                  {p.badge}
                </div>
                <span>{p.name}</span>
                <span style={{ fontSize: '0.75rem', color: 'var(--text-muted)' }}>
                  {countForPlatform > 0 ? `Загружено: ${countForPlatform}` : 'Нет шаблонов'}
                </span>
              </button>
            );
          })}
        </div>

        {/* Инструкция под выбранную площадку */}
        <div
          style={{
            background: 'var(--bg-glass)',
            border: '1px solid var(--border-color)',
            borderRadius: 'var(--radius-md)',
            padding: '1rem 1.25rem',
          }}
        >
          <h4 style={{ marginBottom: '0.5rem' }}>
            Как получить эталонный шаблон ({currentPlatformMeta.name})
          </h4>
          <ol
            style={{
              paddingLeft: '1.25rem',
              color: 'var(--text-secondary)',
              fontSize: '0.9rem',
              lineHeight: 1.6,
            }}
          >
            {(PLATFORM_INSTRUCTIONS[selectedPlatform] || PLATFORM_INSTRUCTIONS.ozon).map(
              (step, idx) => (
                <li key={idx}>{step}</li>
              )
            )}
          </ol>
        </div>
      </div>

      {/* 2. Форма загрузки эталонного шаблона (R58: только админам —
          эталон влияет на экспорт всех; пользователям — блок «Мои шаблоны») */}
      {isAdmin ? (
      <form className="card" onSubmit={handleUpload} style={{ marginBottom: '1.5rem' }}>
        <h3
          style={{
            marginBottom: '0.75rem',
            fontSize: '1.05rem',
            display: 'flex',
            alignItems: 'center',
            gap: '0.5rem',
          }}
        >
          <Icon name="template" size={18} /> 2. Загрузить эталонный шаблон для{' '}
          <span style={{ color: currentPlatformMeta.color }}>{currentPlatformMeta.name}</span>
        </h3>

        <div
          style={{
            display: 'flex',
            gap: '0.75rem',
            alignItems: 'center',
            flexWrap: 'wrap',
          }}
        >
          <div style={{ flex: '1 1 280px' }}>
            <input
              className="form-input"
              type="text"
              list={`tpl-spec-names-${selectedPlatform}`}
              value={categoryName}
              onChange={(e) => setCategoryName(e.target.value)}
              placeholder={
                selectedPlatform === 'yandex'
                  ? 'Универсальный (все категории)'
                  : 'Универсальный (все категории) или Одежда / Футболка'
              }
            />
            <datalist id={`tpl-spec-names-${selectedPlatform}`}>
              <option value={UNIVERSAL_LABEL} />
              {specNames.map((n) => (
                <option key={n} value={n} />
              ))}
            </datalist>
          </div>

          {categoryName !== UNIVERSAL_LABEL && (
            <Button
              type="button"
              variant="outline"
              onClick={() => setCategoryName(UNIVERSAL_LABEL)}
              title="Использовать этот шаблон как единый для всех категорий площадки"
            >
              Сделать универсальным
            </Button>
          )}

          <div>
            <input
              ref={fileInputRef}
              type="file"
              accept=".xlsx"
              onChange={handleFileChange}
              style={{ color: 'var(--text-secondary)', fontSize: '0.9rem' }}
            />
          </div>

          <Button type="submit" disabled={uploading || !file} loading={uploading}>
            <Icon name="import" size={16} /> Сохранить эталон
          </Button>
        </div>

        <p className="form-hint" style={{ marginTop: '0.6rem', marginBottom: 0 }}>
          💡 Если указано <strong>«{UNIVERSAL_LABEL}»</strong> (или если это единственный
          загруженный шаблон для площадки), система будет автоматически использовать его при
          выгрузке любых товаров на <strong>{currentPlatformMeta.name}</strong>: удалит пример из
          шаблона и запишет ваши товары в оригинальные столбцы.
        </p>
      </form>
      ) : (
        <div className="card" style={{ marginBottom: '1.5rem' }}>
          <p className="form-hint" style={{ margin: 0 }}>
            🔒 Загрузка общих эталонов доступна администраторам. Свой шаблон для{' '}
            <strong>{currentPlatformMeta.name}</strong> вы можете загрузить в блоке «Мои
            шаблоны» ниже — он будет приоритетнее общего эталона.
          </p>
        </div>
      )}

      {/* 3. Список загруженных эталонов */}
      <div className="card">
        <div
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            flexWrap: 'wrap',
            gap: '0.75rem',
            marginBottom: '1rem',
          }}
        >
          <h3 style={{ margin: 0, fontSize: '1.05rem' }}>
            Загруженные эталонные шаблоны ({visibleTemplates.length})
          </h3>

          <div style={{ display: 'flex', gap: '0.4rem', flexWrap: 'wrap' }}>
            <Button
              variant={filterPlatform === 'all' ? 'primary' : 'secondary'}
              onClick={() => setFilterPlatform('all')}
            >
              Все ({templates.length})
            </Button>
            {PLATFORM_OPTIONS.map((p) => {
              const cnt = templates.filter((t) => (t.platform || 'ozon') === p.id).length;
              return (
                <Button
                  key={p.id}
                  variant={filterPlatform === p.id ? 'primary' : 'secondary'}
                  onClick={() => setFilterPlatform(p.id)}
                >
                  {p.name} ({cnt})
                </Button>
              );
            })}
          </div>
        </div>

        {visibleTemplates.length === 0 ? (
          <div className="empty-state" style={{ padding: '2rem 1rem' }}>
            <p className="empty-state-text">
              Эталонные шаблоны пока не загружены. Скачайте шаблон в кабинете площадки и загрузите
              его в форме выше.
            </p>
          </div>
        ) : (
          <div className="table-scroll">
            <table className="stats-table">
              <thead>
                <tr>
                  <th>Площадка</th>
                  <th>Назначение / Категория</th>
                  <th>Файл</th>
                  <th>Столбцов</th>
                  {/* Аудит R51-7: «Кто загрузил» убрано — бэкенд больше не
                      раскрывает логин админа в пользовательских ответах */}
                  <th>Дата загрузки</th>
                  <th style={{ textAlign: 'right' }}>Действия</th>
                </tr>
              </thead>
              <tbody>
                {visibleTemplates.map((t) => {
                  const pl = t.platform || 'ozon';
                  const pMeta = PLATFORM_OPTIONS.find((p) => p.id === pl) || PLATFORM_OPTIONS[1];
                  return (
                    <tr key={`${pl}::${t.category_name}`}>
                      <td>
                        <span
                          className="source-badge"
                          style={{
                            borderColor: pMeta.color,
                            color: pMeta.color,
                            fontWeight: 700,
                          }}
                        >
                          {pMeta.name}
                        </span>
                      </td>
                      <td style={{ fontWeight: 600, color: 'var(--text-primary)' }}>
                        {t.category_name}
                      </td>
                      <td style={{ fontFamily: 'monospace', fontSize: '0.82rem' }}>{t.file}</td>
                      <td>{t.columns ?? '—'}</td>
                      <td>{formatDate(t.uploaded_at)}</td>
                      <td style={{ textAlign: 'right' }}>
                        <div className="row-actions">
                          <Button
                            variant="secondary"
                            onClick={() => handleDownload(t)}
                            title="Скачать исходный эталонный файл"
                          >
                            <Icon name="import" size={14} /> Скачать
                          </Button>
                          <Button
                            variant="outline"
                            onClick={() => handleDelete(t)}
                            title="Удалить эталон"
                            style={{ color: 'var(--accent-danger)' }}
                          >
                            <Icon name="trash" size={14} />
                          </Button>
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* 4. R58: Мои шаблоны — загрузка (личный scope, приоритет при выгрузке) */}
      <form className="card" onSubmit={handleMyUpload} style={{ marginBottom: '1.5rem' }}>
        <h3
          style={{
            marginBottom: '0.75rem',
            fontSize: '1.05rem',
            display: 'flex',
            alignItems: 'center',
            gap: '0.5rem',
          }}
        >
          <Icon name="template" size={18} /> 4. Мои шаблоны ({' '}
          <span style={{ color: currentPlatformMeta.color }}>{currentPlatformMeta.name}</span>)
        </h3>
        <p className="form-hint" style={{ marginTop: 0 }}>
          Личный шаблон используется ТОЛЬКО для ваших выгрузок и приоритетнее общего эталона.
          Дубликаты не сохраняются: одинаковые файл (по наполнению) и название (в рамках
          площадки) отклоняются с пояснением.
        </p>

        <div style={{ display: 'flex', gap: '0.75rem', alignItems: 'center', flexWrap: 'wrap' }}>
          <div style={{ flex: '1 1 280px' }}>
            <input
              className="form-input"
              type="text"
              list={`tpl-spec-names-${selectedPlatform}`}
              value={myCategoryName}
              onChange={(e) => setMyCategoryName(e.target.value)}
              placeholder={
                selectedPlatform === 'yandex'
                  ? 'Универсальный (все категории)'
                  : 'Универсальный (все категории) или Одежда / Футболка'
              }
            />
          </div>
          <div>
            <input
              ref={myFileInputRef}
              type="file"
              accept=".xlsx"
              onChange={(e) => {
                setMyFile(e.target.files?.[0] || null);
              }}
              style={{ color: 'var(--text-secondary)', fontSize: '0.9rem' }}
            />
          </div>
          <Button type="submit" disabled={uploadingMy || !myFile} loading={uploadingMy}>
            <Icon name="import" size={16} /> Сохранить мой шаблон
          </Button>
        </div>

        {myStatus && (
          <p className="form-hint" style={{ marginTop: '0.6rem', marginBottom: 0 }}>
            {myStatus.source === 'personal' && (
              <>
                ✅ При выгрузке «{myStatus.category}» сработает <strong>ваш личный шаблон</strong>{' '}
                (приоритетнее общего эталона «{myStatus.global?.category_name || '—'}»).
              </>
            )}
            {myStatus.source === 'global' && (
              <>
                ℹ️ Личного шаблона для «{myStatus.category}» нет — сработает общий эталон «
                {myStatus.global?.category_name || '—'}». Загрузите свой, чтобы переопределить.
              </>
            )}
            {!myStatus.source && (
              <>
                ⚠️ Ни личного шаблона, ни общего эталона для «{myStatus.category}» — выгрузка
                соберётся резервным генератором по структуре площадки.
              </>
            )}
          </p>
        )}
      </form>

      {/* 5. R58: список личных шаблонов */}
      <div className="card">
        <div
          style={{
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            flexWrap: 'wrap',
            gap: '0.75rem',
            marginBottom: '1rem',
          }}
        >
          <h3 style={{ margin: 0, fontSize: '1.05rem' }}>
            Мои шаблоны ({myTemplates.length}) — только ваши выгрузки
          </h3>
          <Button variant="secondary" onClick={loadMyTemplates}>
            <Icon name="refresh" size={16} /> Обновить
          </Button>
        </div>

        {myTemplates.length === 0 ? (
          <div className="empty-state" style={{ padding: '2rem 1rem' }}>
            <p className="empty-state-text">
              Личных шаблонов пока нет. Скачайте шаблон в кабинете площадки и загрузите его в
              форме выше — он будет использоваться только для ваших выгрузок.
            </p>
          </div>
        ) : (
          <div className="table-scroll">
            <table className="stats-table">
              <thead>
                <tr>
                  <th>Площадка</th>
                  <th>Название / Категория</th>
                  <th>Столбцов</th>
                  <th>Дата загрузки</th>
                  <th style={{ textAlign: 'right' }}>Действия</th>
                </tr>
              </thead>
              <tbody>
                {myTemplates.map((t) => {
                  const pl = t.platform || 'ozon';
                  const pMeta = PLATFORM_OPTIONS.find((p) => p.id === pl) || PLATFORM_OPTIONS[1];
                  return (
                    <tr key={`my-${pl}::${t.category_name}`}>
                      <td>
                        <span
                          className="source-badge"
                          style={{
                            borderColor: pMeta.color,
                            color: pMeta.color,
                            fontWeight: 700,
                          }}
                        >
                          {pMeta.name}
                        </span>
                      </td>
                      <td style={{ fontWeight: 600, color: 'var(--text-primary)' }}>
                        {t.category_name}
                      </td>
                      <td>{t.columns ?? '—'}</td>
                      <td>{formatDate(t.uploaded_at)}</td>
                      <td style={{ textAlign: 'right' }}>
                        <div className="row-actions">
                          <Button
                            variant="secondary"
                            onClick={() => handleMyDownload(t)}
                            title="Скачать исходный файл"
                          >
                            <Icon name="import" size={14} /> Скачать
                          </Button>
                          <Button
                            variant="outline"
                            onClick={() => handleMyDelete(t)}
                            title="Удалить личный шаблон"
                            style={{ color: 'var(--accent-danger)' }}
                          >
                            <Icon name="trash" size={14} />
                          </Button>
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
};

export default TemplatesPage;
