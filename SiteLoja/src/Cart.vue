<script setup>
import { computed, onUnmounted, shallowRef } from 'vue'
import { money } from './catalog.js'
import { changeQuantity, getCart, subscribe } from './cart.js'
import Checkout from './Checkout.vue'

const props = defineProps({ close: Function, products: Array })
const quantities = shallowRef(getCart())
const unsubscribe = subscribe(() => { quantities.value = getCart() })
onUnmounted(unsubscribe)
const items = computed(() => props.products.filter(p => quantities.value[p.id] > 0))
const subtotal = computed(() => items.value.reduce((sum, p) => sum + p.price * quantities.value[p.id], 0))
</script>

<template>
  <div class="drawer">
    <header><h2 id="cart-title">Sua sacola</h2><button class="close" aria-label="Fechar sacola" @click="close">×</button></header>
    <template v-if="items.length">
      <ul class="cart-lines">
        <li v-for="p in items" :key="p.id">
          <div><strong>{{ p.name }}</strong><small>{{ p.detail }}</small></div>
          <b>{{ money(p.price * quantities[p.id]) }}</b>
          <div class="stepper">
            <button :aria-label="'Retirar uma unidade de ' + p.name" @click="changeQuantity(p, -1)">−</button>
            <span>{{ quantities[p.id] }}</span>
            <button :aria-label="'Adicionar uma unidade de ' + p.name" :disabled="quantities[p.id] >= p.stock" @click="changeQuantity(p, 1)">+</button>
          </div>
        </li>
      </ul>
      <div class="subtotal"><span>Subtotal</span><strong>{{ money(subtotal) }}</strong></div>
    </template>
    <p v-else>Sua sacola está vazia.</p>
    <Checkout :items="items" />
    <button class="add" @click="close">Continuar comprando</button>
  </div>
</template>
