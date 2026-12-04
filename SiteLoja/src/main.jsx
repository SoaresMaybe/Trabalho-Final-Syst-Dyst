import React, { useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { createRoot } from 'react-dom/client'
import { createApp } from 'vue'
import Cart from './Cart.vue'
import { loadProducts, money } from './catalog.js'
import { changeQuantity, getCart, reconcileCart, subscribe } from './cart.js'
import './style.css'

const normalize = text => text.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase().trim()

function Book({ product }) {
  return <div aria-hidden="true" className={'book ' + product.id}>
    <span className="imprint">FÓLIO</span>
    <span className="cover-title">{product.name.split(' ').at(-1)}</span>
    <span className="cover-art" />
  </div>
}

function App() {
  const [products, setProducts] = useState(null)
  const [failed, setFailed] = useState(false)
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    loadProducts(controller.signal).then(items => {
      if (controller.signal.aborted) return
      reconcileCart(items)
      setProducts(items)
    }).catch(() => {
      if (!controller.signal.aborted) setFailed(true)
    })
    return () => controller.abort()
  }, [attempt])

  if (products !== null) return <Store available={products}/>
  return <main className="wrap catalog-status">
    <h1>Fólio Papelaria</h1>
    {failed ? <>
      <p role="alert">Não foi possível carregar o catálogo.</p>
      <button className="action" onClick={() => { setFailed(false); setAttempt(n => n + 1) }}>Tentar novamente</button>
    </> : <p role="status">Carregando catálogo…</p>}
  </main>
}

function Store({ available }) {
  const categories = ['Todos', ...new Set(available.map(p => p.category))]
  const featured = available.slice(0, 3)
  const [category, setCategory] = useState('Todos')
  const [query, setQuery] = useState('')
  const [slide, setSlide] = useState(0)
  const [notice, setNotice] = useState('')
  const cart = useSyncExternalStore(subscribe, getCart)
  const dialog = useRef(null)
  const cartHost = useRef(null)
  const hero = featured[slide]
  const matches = available.filter(p =>
    (category === 'Todos' || p.category === category) && normalize(p.name).includes(normalize(query)))

  useEffect(() => {
    const app = createApp(Cart, { products: available, close: () => dialog.current.close() })
    app.mount(cartHost.current)
    return () => app.unmount()
  }, [available])

  function add(p) {
    changeQuantity(p, 1)
    setNotice(p.name + ' na sacola: ' + getCart()[p.id])
  }

  return <>
    <header className="top"><div className="wrap bar">
      <a className="logo" href="#inicio">fólio<span>.</span></a>
      <nav><a href="#catalogo">Catálogo</a>
        <button className="bag" onClick={() => dialog.current.showModal()}>Sacola <b>{Object.values(cart).reduce((a,b) => a+b, 0)}</b></button>
      </nav>
    </div></header>
    <main id="inicio" className="wrap">
      {hero && <section className={'hero scene-' + hero.id} aria-label="Produtos em destaque">
        <div className="hero-copy">
          <span className="eyebrow">Destaque da coleção</span>
          <h1>{hero.name}</h1><p>{hero.detail} <span> / </span> {money(hero.price)}</p>
          <button className="action" disabled={cart[hero.id] >= hero.stock} onClick={() => add(hero)}>{cart[hero.id] >= hero.stock ? 'Limite em estoque' : 'Adicionar à sacola'}</button>
        </div>
        <div className="hero-art"><Book product={hero}/></div>
        <div className="slides">{featured.map((p,i) => <button key={p.id} aria-label={'Mostrar ' + p.name} aria-pressed={i === slide} onClick={() => setSlide(i)} />)}</div>
      </section>}
      <section id="catalogo"><div className="catalog-head"><h2>Catálogo</h2>
        <input type="search" aria-label="Buscar produtos" placeholder="Buscar produtos" value={query} onChange={e => setQuery(e.target.value)}/>
      </div>
      <div className="filters">{categories.map(c => <button key={c} aria-pressed={c === category} onClick={() => setCategory(c)}>{c}</button>)}</div>
      <div className="grid">{matches.map(p => <article key={p.id}>
        <div className={'product-art scene-' + p.id}><Book product={p}/></div>
        <div className="product-head"><h3>{p.name}</h3><strong>{money(p.price)}</strong></div>
        <p>{p.detail}</p>
        <button className="add" disabled={cart[p.id] >= p.stock} onClick={() => add(p)} aria-label={'Adicionar ' + p.name + ' à sacola'}>{cart[p.id] >= p.stock ? 'Limite em estoque' : '+ Adicionar à sacola'}</button>
      </article>)}</div>
      {!matches.length && <p>{available.length ? 'Nenhum produto encontrado.' : 'Nenhum produto disponível em estoque.'}</p>}
      </section>
    </main>
    <footer className="wrap">Fólio Papelaria</footer>
    <span role="status" className="sr-only">{notice}</span>
    <dialog ref={dialog} aria-labelledby="cart-title"><div ref={cartHost}/></dialog>
  </>
}

createRoot(document.getElementById('app')).render(<App/>)
