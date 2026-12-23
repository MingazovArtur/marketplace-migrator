import React, { useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import Button from '../components/common/Button';
import Icon from '../components/icons';
import { useConstructor } from '../hooks/useConstructor';
import * as kaspiApi from '../api/kaspi';

/**
 * ConstructorPage — конструктор карточки товара (Коммит 16).
 *
 * Селектор площадки (Kaspi/Uzum-off — disabled с тултипом) → поиск
 * категории → форма из спеков площадки (канонические поля по группам +
 * атрибуты категории: enum/multi/number/boolean/text) → карточки с
 * автосохранением → «Проверить перед выгрузкой» → выгрузка официального
 * шаблона существующим контуром (авторизован) / перенос в аккаунт
 * (аноним после регистрации).
 *
 * Работает в двух режимах одним кодом:
 *  - гость  (/constructor, public-layout): карточки в анонимной сессии
 *            (≤3, TTL 24 ч), кнопка «Сохранить в аккаунт» открывает
 *            регистрацию (onOpenAuth), после входа — автоперенос;
 *  - аккаунт (сайдбар «Конструктор»): карточки — товары аккаунта,
 *            выгрузка сразу (квота/макро-гейты — внутри контура экспорта).
 */

const GROUP_TITLES = {
  basic: 'Основное',
  logistics: 'Логистика и коды',
  package: 'Упаковка',
  attributes: 'Атрибуты категории',
};

/* Группы канонических полей сворачиваем (форма остаётся компактной) */
const COLLAPSIBLE_GROUPS = new Set(['logistics', 'package']);

const ConstructorPage = ({
  isAuthenticated = false,
  onOpenAuth,
  onNotify = () => {},
  onExport,
}) => {
  const navigate = useNavigate();
  const c = useConstructor({ isAuthenticated, onNotify });
  const [openGroups, setOpenGroups] = useState({});

  /* Токен Kaspi API (Коммит 13): при наличии — кнопка «Создать через API»
     (write-контур на /kaspi), без токена — файловая полоса с тултипом */
  const kaspiTokenQuery = useQuery({
    queryKey: ['kaspi-api-token'],
    queryFn: kaspiApi.getApiTokenInfo,
    enabled: isAuthenticated,
    staleTime: 60_000,
  });
  const hasKaspiToken = kaspiTokenQuery.data?.data?.has_token === true;
  const kaspiApiDisabled = kaspiTokenQuery.data?.disabled === true;

  const activeIssues = useMemo(() => {
    if (!c.activeCard) return [];
    return c.issuesByCard.get(c.activeCard.id) || [];
  }, [c.activeCard, c.issuesByCard]);

  const errorIssues = activeIssues.filter((i) => i.level === 'error');
  const warnIssues = activeIssues.filter((i) => i.level !== 'error');

  /* Коммит 17: чеклист документов активной карточки из прогона валидации
   * (validate_cards отдаёт preexport.checklist по всем карточкам партии) */
  const activeCardChecklist = useMemo(() => {
    if (!c.activeCard) return [];
    const entry = (c.validation?.preexport?.checklist || []).find(
      (x) => String(x.product_id) === String(c.activeCard.id)
    );
    return (entry?.required || []).filter((d) => d.status !== 'not_required');
  }, [c.activeCard, c.validation]);

  const toggleGroup = (g) => setOpenGroups((s) => ({ ...s, [g]: !s[g] }));

  /* Выгрузка: авторизован — существующий контур экспорта (модалка
     экспорта с выбранными id — квота/макро-гейты внутри); аноним —
     сначала регистрация (гейт), перенос и выгрузка после входа */
  const handleExport = () => {
    if (!isAuthenticated) {
      onOpenAuth?.('register');
      onNotify(
        'Создайте аккаунт — карточки перенесём автоматически, файл можно будет скачать сразу',
      );
      return;
    }
    const ids = c.cards.map((card) => card.id).filter(Number.isInteger);
    if (ids.length === 0) {
      onNotify('Заполните карточку и подождите сохранения (пару секунд)');
      return;
    }
    onExport?.(ids);
  };

  const setValue = (field, value) => {
    if (!c.activeCard) return;
    if (field.group === 'attributes') {
      c.updateCard(c.activeCard.id, {
        attributes: { ...c.activeCard.attributes, [field.code]: value },
        attr_names: { ...c.activeCard.attr_names, [field.code]: field.label },
      });
    } else {
      c.updateCard(c.activeCard.id, { [field.code]: value });
    }
  };

  const valueOf = (field) => {
    if (!c.activeCard) return '';
    if (field.group === 'attributes') return c.activeCard.attributes?.[field.code] ?? '';
    return c.activeCard[field.code] ?? '';
  };

  return (
    <div className="constructor-page">
      <header className="constructor-head">
        <div>
          <h1>Конструктор карточки товара</h1>
          <p className="constructor-sub">
            Соберите карточку под требования площадки: форма строится из официальных
            спецификаций, проверка — по правилам выгрузки.{' '}
            {!isAuthenticated && (
              <>
                Без регистрации — до {c.limits.max_cards} карточек на{' '}
                {c.limits.ttl_hours} ч.
              </>
            )}
          </p>
        </div>
        <div className="constructor-head-actions">
          {!kaspiApiDisabled && isAuthenticated && (
            <Button
              variant="outline"
              title={
                hasKaspiToken
                  ? 'Отправить карточки напрямую в Kaspi через API (модерация до 3 рабочих дней)'
                  : 'Нужен токен Kaspi API — сохраните его на странице Kaspi'
              }
              onClick={() => {
                if (hasKaspiToken) {
                  navigate('/kaspi');
                  onNotify('Выберите карточки и нажмите DRY-RUN на странице Kaspi');
                } else {
                  navigate('/kaspi');
                  onNotify('Сначала сохраните токен Kaspi API (карточка «Токен» на странице Kaspi)');
                }
              }}
            >
              <Icon name="export" size={16} />
              {hasKaspiToken ? 'Создать через API' : 'Создать на Kaspi'}
            </Button>
          )}
          <Button variant="outline" onClick={c.validateAll} disabled={c.busy || c.cards.length === 0}>
            <Icon name="check" size={16} /> Проверить перед выгрузкой
          </Button>
          <Button variant="primary" onClick={handleExport} disabled={c.cards.length === 0}>
            <Icon name="export" size={16} /> Выгрузить шаблон
          </Button>
        </div>
      </header>

      {c.error && (
        <div className="alert alert-error" role="alert">
          <div>
            {c.error.message}
            {c.error.retryAfter > 0 && (
              <span className="constructor-hint">
                {' '}
                — повторите через {Math.ceil(c.error.retryAfter / 60)} мин
              </span>
            )}
          </div>
          <Button variant="outline" onClick={c.clearError}>
            <Icon name="close" size={14} />
          </Button>
        </div>
      )}

      <div className="constructor-grid">
        {/* ==================== Левая колонка: карточки ==================== */}
        <aside className="constructor-cards card">
          <div className="constructor-cards-head">
            <h2>Карточки ({c.cards.length})</h2>
            <Button
              variant="outline"
              onClick={c.addCard}
              disabled={!c.category || c.formLoading}
              title={
                !c.category
                  ? 'Сначала выберите категорию'
                  : 'Новая карточка выбранной категории'
              }
            >
              <Icon name="plus" size={16} /> Добавить
            </Button>
          </div>
          {c.cards.length === 0 && (
            <p className="constructor-hint">
              Выберите площадку и категорию, затем нажмите «Добавить» — форма карточки
              соберётся из спецификаций площадки.
            </p>
          )}
          <ul className="constructor-cards-list">
            {c.cards.map((card) => {
              const issues = c.issuesByCard.get(card.id) || [];
              const errs = issues.filter((i) => i.level === 'error').length;
              return (
                <li key={card.id}>
                  <button
                    type="button"
                    className={`constructor-card-item ${card.id === c.activeCardId ? 'active' : ''}`}
                    onClick={() => c.setActiveCardId(card.id)}
                  >
                    <span className="constructor-card-name">{card.name || 'Без названия'}</span>
                    <span className="constructor-card-meta">
                      {card.sku || card.category_name || '—'}
                      {c.validation && (
                        <span className={`badge ${errs ? 'badge-error' : 'badge-ok'}`}>
                          {errs ? `${errs} ошибок` : 'готова'}
                        </span>
                      )}
                    </span>
                  </button>
                  <button
                    type="button"
                    className="constructor-card-del"
                    title="Удалить карточку"
                    onClick={() => c.removeCard(card.id)}
                  >
                    <Icon name="trash" size={14} />
                  </button>
                </li>
              );
            })}
          </ul>

          {!isAuthenticated && (
            <div className="constructor-gate card">
              <p>
                {c.cards.length >= c.limits.max_cards
                  ? `Достигнут лимит анонимного режима (${c.limits.max_cards} карточки).`
                  : 'Анонимный режим: карточки живут в сессии браузера.'}
              </p>
              <Button variant="primary" onClick={() => onOpenAuth?.('register')}>
                Сохранить в аккаунт
              </Button>
              <p className="constructor-hint">
                После регистрации карточки перенесём автоматически — и можно выгрузить
                официальный шаблон площадки.
              </p>
            </div>
          )}
        </aside>

        {/* ==================== Правая колонка: площадка → форма ==================== */}
        <section className="constructor-main">
          {/* Площадка */}
          <div className="card constructor-block">
            <h2>1. Площадка</h2>
            <div className="constructor-platforms">
              {c.platforms.map((p) => (
                <button
                  key={p.id}
                  type="button"
                  className={`constructor-platform ${c.platform === p.id ? 'active' : ''}`}
                  disabled={!p.enabled}
                  title={p.enabled ? p.name : p.reason}
                  onClick={() => c.setPlatform(p.id)}
                >
                  {p.name}
                  {!p.enabled && <Icon name="lock" size={14} />}
                </button>
              ))}
            </div>
          </div>

          {/* Категория */}
          <div className="card constructor-block">
            <h2>2. Категория</h2>
            <input
              type="search"
              className="constructor-search"
              placeholder="Начните вводить категорию…"
              value={c.categorySearch}
              onChange={(e) => c.setCategorySearch(e.target.value)}
            />
            {c.category && (
              <p className="constructor-selected">
                <Icon name="check" size={14} /> {c.category.path || c.category.name}
              </p>
            )}
            {c.categories.loading && <p className="constructor-hint">Ищем категории…</p>}
            {!c.categories.loading && c.categories.items.length === 0 && !c.category && (
              <p className="constructor-hint">
                Ничего не нашлось. Проверьте, загружены ли спецификации площадки
                (страница «Спецификации»).
              </p>
            )}
            <ul className="constructor-categories">
              {c.categories.items.map((cat) => (
                <li key={cat.code}>
                  <button
                    type="button"
                    className={`constructor-category ${c.category?.code === cat.code ? 'active' : ''}`}
                    onClick={() => c.selectCategory(cat)}
                  >
                    {cat.path || cat.name}
                  </button>
                </li>
              ))}
            </ul>
            {c.categories.total > c.categories.items.length && (
              <p className="constructor-hint">
                Показано {c.categories.items.length} из {c.categories.total} — уточните
                запрос
              </p>
            )}
          </div>

          {/* Форма карточки */}
          <div className="card constructor-block">
            <h2>
              3. Карточка
              {c.form?.category_name && (
                <span className="constructor-hint"> — {c.form.category_name}</span>
              )}
            </h2>

            {!c.category && <p className="constructor-hint">Выберите категорию выше.</p>}
            {c.formLoading && <p className="constructor-hint">Собираем форму из спецификаций…</p>}
            {c.form?.notes?.map((note) => (
              <p key={note} className="constructor-note">
                <Icon name="info" size={14} /> {note}
              </p>
            ))}

            {c.form && !c.activeCard && (
              <p className="constructor-hint">
                Форма готова ({c.form.fields.length} полей) — нажмите «Добавить» в списке
                карточек.
              </p>
            )}

            {c.form && c.activeCard && (
              <form className="constructor-form" onSubmit={(e) => e.preventDefault()}>
                {Object.entries(groupFields(c.form.fields)).map(([group, fields]) => {
                  const collapsible = COLLAPSIBLE_GROUPS.has(group);
                  const open = !collapsible || openGroups[group];
                  return (
                    <fieldset key={group} className="constructor-fieldset">
                      <legend>
                        {GROUP_TITLES[group] || group}
                        {collapsible && (
                          <button type="button" className="link" onClick={() => toggleGroup(group)}>
                            {open ? 'скрыть' : 'показать'}
                          </button>
                        )}
                      </legend>
                      {open && (
                        <div className="constructor-fields">
                          {fields.map((f) => (
                            <label key={f.code} className={`constructor-field ${f.type}`}>
                              <span className="constructor-label">
                                {f.label}
                                {f.mandatory && <em className="req">*</em>}
                                {f.unit && <small>, {f.unit}</small>}
                              </span>
                              <FieldInput field={f} value={valueOf(f)} onChange={setValue} />
                              {f.hint && <small className="constructor-hint">{f.hint}</small>}
                            </label>
                          ))}
                        </div>
                      )}
                    </fieldset>
                  );
                })}

                {/* Итоги проверки активной карточки */}
                {c.validation && (
                  <div className="constructor-checklist">
                    <h3>
                      Проверка карточки
                      {errorIssues.length === 0 ? (
                        <span className="badge badge-ok">готова к выгрузке</span>
                      ) : (
                        <span className="badge badge-error">
                          {errorIssues.length} ошибок
                        </span>
                      )}
                    </h3>
                    {activeIssues.length === 0 && (
                      <p className="constructor-hint">Замечаний нет.</p>
                    )}
                    {errorIssues.map((i, idx) => (
                      <p key={`e${idx}`} className="constructor-issue error">
                        <Icon name="alert" size={14} /> {i.message}
                      </p>
                    ))}
                    {warnIssues.map((i, idx) => (
                      <p key={`w${idx}`} className="constructor-issue warning">
                        <Icon name="warning" size={14} /> {i.message}
                      </p>
                    ))}

                    {/* Коммит 17: чеклист документов по ТН ВЭД активной
                        карточки (статусы отмечаются в окне выгрузки) */}
                    {activeCardChecklist.length > 0 && (
                      <div style={{ marginTop: '0.5rem' }}>
                        <p className="constructor-hint" style={{ marginBottom: '0.25rem' }}>
                          Документы по коду ТН ВЭД (справочно):
                        </p>
                        {activeCardChecklist.map((doc) => (
                          <p
                            key={doc.doc_type}
                            className="constructor-issue"
                            style={{ background: 'var(--bg-secondary, #f6f7f9)', borderRadius: 6, padding: '0.35rem 0.5rem' }}
                          >
                            <Icon name="book" size={14} /> <b>{doc.doc_label}</b> · {doc.regulation}
                            {doc.note ? ` — ${doc.note}` : ''}
                          </p>
                        ))}
                        <p style={{ fontSize: '0.75rem', color: 'var(--text-muted)', margin: 0 }}>
                          Чеклист справочный и не является юридической консультацией: финальное
                          решение — орган по сертификации. Статусы документов отметьте в окне
                          выгрузки.
                        </p>
                      </div>
                    )}
                  </div>
                )}
              </form>
            )}
          </div>
        </section>
      </div>
    </div>
  );
};

/* Поле формы под тип атрибута спека (ТЗ: string|number|boolean|enum|multi) */
const FieldInput = ({ field, value, onChange }) => {
  const common = {
    value: value ?? '',
    onChange: (e) => onChange(field, e.target.value),
    'aria-label': field.label,
  };
  switch (field.type) {
    case 'enum':
      return (
        <select {...common}>
          <option value="">— не выбрано —</option>
          {(field.values || []).map((v) => (
            <option key={v} value={v}>
              {v}
            </option>
          ))}
        </select>
      );
    case 'multi':
      return (
        <MultiSelect
          options={field.values || []}
          selected={String(value || '').split(';').filter(Boolean)}
          onChange={(items) => onChange(field, items.join(';'))}
        />
      );
    case 'boolean':
      return (
        <input
          type="checkbox"
          checked={Boolean(value)}
          onChange={(e) => onChange(field, e.target.checked)}
          aria-label={field.label}
        />
      );
    case 'number':
      return <input type="number" min="0" step="any" {...common} />;
    default:
      return (
        <textarea
          rows={field.code === 'description' ? 4 : 1}
          maxLength={field.maxlen}
          {...common}
        />
      );
  }
};

/* Multi-атрибут без библиотек: чипы-кнопки по словарю + свободный ввод */
const MultiSelect = ({ options, selected, onChange }) => (
  <div className="constructor-multi">
    {options.map((opt) => {
      const on = selected.includes(opt);
      return (
        <button
          key={opt}
          type="button"
          className={`chip ${on ? 'on' : ''}`}
          onClick={() => onChange(on ? selected.filter((s) => s !== opt) : [...selected, opt])}
        >
          {opt}
        </button>
      );
    })}
    {selected.filter((s) => !options.includes(s)).map((extra) => (
      <button key={extra} type="button" className="chip on" onClick={() => onChange(selected.filter((s) => s !== extra))}>
        {extra}
      </button>
    ))}
  </div>
);

/* Поля формы по группам с сохранением исходного порядка */
function groupFields(fields) {
  const groups = {};
  (fields || []).forEach((f) => {
    const g = f.group || 'basic';
    (groups[g] = groups[g] || []).push(f);
  });
  return groups;
}

export default ConstructorPage;
