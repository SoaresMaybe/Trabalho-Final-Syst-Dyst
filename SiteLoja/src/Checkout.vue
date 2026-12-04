<script setup>
import { nextTick, onMounted, ref } from 'vue'
import { getCart, changeQuantity } from './cart.js'
import { money } from './catalog.js'

const props = defineProps({ items: Array })
const session = ref(null)
const busy = ref(false)
const notice = ref('')
const orders = ref(null)
const googleButton = ref(null)
const signingIn = ref(false)
let sdk
let attempt

async function refresh() {
  const response = await fetch('/auth/sessao', { cache: 'no-store' })
  if (!response.ok) throw new Error('Não foi possível consultar a sessão da loja.')
  session.value = await response.json()
}

async function run(action) {
  if (busy.value) return
  busy.value = true
  notice.value = ''
  try {
    await action()
  } catch (error) {
    notice.value = error instanceof TypeError ? 'Falha de conexão. Tente novamente.' : error.message
  } finally {
    busy.value = false
  }
}

async function request(path, options = {}) {
  const response = await fetch(path, { ...options, headers: {
    'X-CSRF-TOKEN': session.value.csrf, ...options.headers,
  } })
  if (response.status === 401 || response.status === 403) {
    orders.value = null
    signingIn.value = false
    await refresh()
    throw new Error('A autenticação expirou ou foi recusada. Tente novamente.')
  }
  return response
}

function loadGoogle() {
  if (!sdk) sdk = new Promise((resolve, reject) => {
    const script = document.createElement('script')
    script.src = 'https://accounts.google.com/gsi/client'
    script.async = true
    script.onload = () => resolve(window.google.accounts.id)
    script.onerror = () => {
      sdk = null
      script.remove()
      reject(new Error('Não foi possível carregar o login do Google. Tente novamente.'))
    }
    document.head.append(script)
  })
  return sdk
}

async function showGoogle() {
  await refresh()
  if (session.value.cliente) return
  if (!session.value.clientId) throw new Error('O login com Google ainda não foi configurado nesta loja.')
  const google = await loadGoogle()
  signingIn.value = true
  await nextTick()
  google.initialize({
    client_id: session.value.clientId,
    nonce: session.value.nonce,
    callback: ({ credential }) => run(async () => {
      const response = await request('/auth/google', { method: 'POST',
        headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ credential }) })
      if (!response.ok) throw new Error('Não foi possível entrar na loja.')
      signingIn.value = false
      await refresh()
    }),
  })
  google.renderButton(googleButton.value, { type: 'standard', text: 'signin_with', locale: 'pt_BR' })
}

function checkoutKey(itens) {
  const signature = JSON.stringify([session.value.cliente, itens])
  try {
    attempt = JSON.parse(sessionStorage.getItem('siteloja.checkout')) ?? attempt
  } catch {}
  if (attempt?.signature !== signature) {
    attempt = { signature, key: crypto.randomUUID() }
    try { sessionStorage.setItem('siteloja.checkout', JSON.stringify(attempt)) } catch {}
  }
  return attempt.key
}

async function buy() {
  const cart = getCart()
  const orderedProducts = props.items.slice()
  const itens = Object.keys(cart).sort().map(produtoId => ({ produtoId, quantidade: cart[produtoId] }))
  const response = await request('/pedidos', { method: 'POST',
    headers: { 'Content-Type': 'application/json', 'Idempotency-Key': checkoutKey(itens) },
    body: JSON.stringify({ itens }) })
  if (response.status === 409) throw new Error('Não foi possível reservar essas quantidades. Confira a sacola.')
  if (!response.ok) throw new Error('Não foi possível confirmar o registro do pedido. Tente novamente.')
  const pedido = await response.json()
  for (const product of orderedProducts) changeQuantity(product, -cart[product.id])
  attempt = null
  try { sessionStorage.removeItem('siteloja.checkout') } catch {}
  orders.value = null
  notice.value = ['RECUSADA_POR_ESTOQUE', 'PAGAMENTO_RECUSADO', 'PAGAMENTO_EXPIRADO'].includes(pedido.status)
    ? descreverStatus(pedido)
    : 'Pedido ' + pedido.id + ' recebido. Acompanhe o andamento em Meus pedidos.'
}

function descreverStatus(pedido) {
  if (pedido.status === 'CRIADA') return 'Aguardando processamento da compra.'
  if (pedido.status === 'PAGAMENTO_RECUSADO') return 'Compra cancelada. O pagamento foi recusado.'
  if (pedido.status === 'PAGAMENTO_EXPIRADO') return 'Compra cancelada. O prazo para confirmar o pagamento terminou.'
  if (pedido.status !== 'RECUSADA_POR_ESTOQUE') return pedido.status.replaceAll('_', ' ')
  const item = pedido.itens.find(item => item.produtoId === pedido.produtoIndisponivel)
  return 'Pedido recusado. Estoque insuficiente para ' + (item?.titulo ?? pedido.produtoIndisponivel) + '.'
}

async function listOrders() {
  const response = await request('/pedidos')
  if (!response.ok) throw new Error('Não foi possível consultar seus pedidos.')
  orders.value = await response.json()
}

async function logout() {
  const response = await request('/auth/logout', { method: 'POST' })
  if (!response.ok) throw new Error('Não foi possível encerrar a sessão.')
  orders.value = null
  session.value = null
  await refresh()
}

onMounted(() => run(refresh))
</script>

<template>
  <section class="checkout" aria-label="Compra e conta">
    <template v-if="session?.cliente">
      <button v-if="items.length" class="action" :disabled="busy" @click="run(buy)">Confirmar compra</button>
      <div class="account-actions">
        <button class="add" :disabled="busy" @click="run(listOrders)">Meus pedidos</button>
        <button class="add" :disabled="busy" @click="run(logout)">Sair</button>
      </div>
      <ul v-if="orders?.length" class="cart-lines">
        <li v-for="order in orders" :key="order.id">
          <div><strong>Pedido {{ order.id }}</strong><small>{{ descreverStatus(order) }}</small></div>
          <b>{{ money(order.totalCentavos) }}</b>
        </li>
      </ul>
      <p v-else-if="orders">Você ainda não fez pedidos.</p>
    </template>
    <div v-else-if="signingIn" ref="googleButton"></div>
    <button v-else class="action" :disabled="busy" @click="run(showGoogle)">
      {{ items.length ? 'Finalizar compra' : 'Entrar na loja' }}
    </button>
    <p v-if="notice" role="status">{{ notice }}</p>
  </section>
</template>
