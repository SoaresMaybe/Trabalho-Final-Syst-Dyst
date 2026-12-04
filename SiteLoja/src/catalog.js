export async function loadProducts(signal) {
  const response = await fetch('/produtos', { signal })
  if (!response.ok) throw new Error('Catálogo indisponível')
  return response.json()
}

const currency = new Intl.NumberFormat('pt-BR', { style: 'currency', currency: 'BRL' })
export const money = cents => currency.format(cents / 100)
