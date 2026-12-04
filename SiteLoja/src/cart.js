const storageKey = 'siteloja.cart.v1'
const listeners = new Set()
let products = []

function readCart() {
  const result = {}
  try {
    const saved = JSON.parse(localStorage.getItem(storageKey)) ?? {}
    for (const product of products) {
      const quantity = saved[product.id]
      if (Number.isInteger(quantity) && quantity > 0 && product.stock > 0) {
        result[product.id] = Math.min(quantity, product.stock)
      }
    }
  } catch {}
  return result
}

let quantities = {}
export const getCart = () => quantities

export function reconcileCart(available) {
  products = available
  save(readCart())
}

export function subscribe(listener) {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

function update(next) {
  quantities = next
  listeners.forEach(listener => listener())
}

export function changeQuantity(product, delta) {
  const next = { ...quantities }
  const quantity = Math.max(0, Math.min(product.stock, (next[product.id] ?? 0) + delta))
  if (quantity) next[product.id] = quantity
  else delete next[product.id]
  save(next)
}

function save(next) {
  update(next)
  try {
    localStorage.setItem(storageKey, JSON.stringify(next))
  } catch {}
}

window.addEventListener('storage', event => {
  if (event.key === storageKey || event.key === null) update(readCart())
})
