import React from 'react';
import { Link } from 'react-router-dom';
import Icon from '../icons';
import Button from '../common/Button';
import ProfileMenu from '../profile/ProfileMenu';

const HelpLink = () => (
  <Link to="/help" className="topbar-help-link" title="Гайд по переносу товаров и справка">
    <Icon name="help" size={18} />
    Помощь
  </Link>
);

/* Коммит 16.1: вход в конструктор из шапки анонимного контура — путь
 * «зашёл с рекламы/SEO → собрал карточку без регистрации» */
const ConstructorLink = () => (
  <Link to="/constructor" className="topbar-help-link" title="Собрать карточку товара без регистрации">
    <Icon name="constructor" size={18} />
    Конструктор
  </Link>
);

/* Коммит 11 (Kaspi): вход в файловую полосу из шапки — SEO-страницы
 * /perenos-*-kaspi ведут сюда же (utm-метками) */
const KaspiLink = () => (
  <Link to="/kaspi" className="topbar-help-link" title="Прайс-лист и привязка карточек Kaspi.kz">
    <Icon name="export" size={18} />
    Kaspi
  </Link>
);

const TopBar = ({ isAuthenticated, user, onOpenAuth, onLogout, onOpenHistory, onNotify }) => (
  <header className="topbar">
    <div className="topbar-brand">
      <span className="topbar-logo">
        <Icon name="logo" size={22} />
      </span>
      <span className="topbar-title">Marketplace Migrator</span>
    </div>

    <div className="topbar-actions">
      {isAuthenticated ? (
        <>
          <HelpLink />
          <ProfileMenu user={user} onLogout={onLogout} onOpenHistory={onOpenHistory} onNotify={onNotify} />
        </>
      ) : (
        <>
          <ConstructorLink />
          <KaspiLink />
          <HelpLink />
          <Button variant="secondary" onClick={() => onOpenAuth('register')}>
            Регистрация
          </Button>
          <Button onClick={() => onOpenAuth('login')}>Войти</Button>
        </>
      )}
    </div>
  </header>
);

export default TopBar;
