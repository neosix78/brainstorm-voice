package it.prezzismart.brainstorm.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.IconButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.width
import it.prezzismart.brainstorm.model.ProductCard

// --- Brand PrezziSmart (Modalità Cliente) ---
private val BrandNavy = Color(0xFF0B1F3A)
private val BrandNavyLight = Color(0xFF12365F)
private val BrandYellow = Color(0xFFF5CE00)
private val SurfaceCard = Color(0xFF0D1117)
private val SurfaceMuted = Color(0xFF1E293B)
private val TextPrimary = Color(0xFFF3F4F6)
private val TextSecondary = Color(0xFFCBD5E1)
private val Good = Color(0xFF34D399)
private val MutedLine = Color(0xFF223047)

/**
 * Schermata Modalità Cliente: carousel di schede prodotto.
 * Presentazionale — riceve le schede già aggregate dal controller
 * (search.results) e le eventuali correzioni in background (product.update).
 *
 * Regole di design: foto grande in alto, nome, attributi (misure/capenza/classe),
 * prezzo de vendita ben visibile; la scheda più economica è evidenziata come
 * "consigliata".
 */
@Composable
fun ProductCardScreen(
    query: String,
    total: Int,
    cards: List<ProductCard>,
    statusMessage: String? = null,
    onCardClick: (ProductCard) -> Unit = {},
    onModeChange: () -> Unit = {},
    onSearch: (String) -> Unit = {},
    onVoiceToggle: () -> Unit = {},
    voiceSearching: Boolean = false,
    onOpenDrawer: () -> Unit = {}
) {
    val searchQuery = remember { mutableStateOf(query) }

    Column(
        modifier = Modifier
            .fillMaxWidth()
            .background(SurfaceCard)
            .padding(top = 12.dp, bottom = 8.dp)
    ) {
        // Top bar brand + toggle
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 16.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween
        ) {
            Column {
                Text(
                    text = "PrezziSmart",
                    color = BrandYellow,
                    fontWeight = FontWeight.Bold,
                    fontSize = 17.sp
                )
                Text(
                    text = "Modalità Cliente",
                    color = TextSecondary,
                    fontSize = 12.sp
                )
            }
            IconButton(onClick = onOpenDrawer) {
                Text("☰", fontSize = 26.sp, color = TextPrimary)
            }
        }

        // Campo di ricerca
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 16.dp, vertical = 4.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            OutlinedTextField(
                value = searchQuery.value,
                onValueChange = { searchQuery.value = it },
                label = { Text("Cerca prodotto…") },
                singleLine = true,
                shape = RoundedCornerShape(24.dp),
                modifier = Modifier
                    .weight(1f)
                    .fillMaxWidth()
            )
            Spacer(Modifier.width(8.dp))
            IconButton(
                onClick = {
                    onSearch(searchQuery.value)
                    searchQuery.value = ""
                },
                modifier = Modifier.size(44.dp)
            ) {
                Text("🔎", fontSize = 22.sp, color = TextPrimary)
            }
            IconButton(
                onClick = onVoiceToggle,
                modifier = Modifier.size(44.dp)
            ) {
                Text(
                    if (voiceSearching) "🔴" else "🎙️",
                    fontSize = 22.sp,
                    color = if (voiceSearching) Color(0xFFEF4444) else TextPrimary
                )
            }
        }

        // Linea ricerca + risultati
        Row(
            modifier = Modifier.padding(horizontal = 16.dp, vertical = 6.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            Text(
                text = if (query.isBlank()) "ricerca prodotto" else query,
                color = if (statusMessage != null) Color(0xFFF59E0B) else TextSecondary,
                fontSize = 13.sp,
                fontWeight = FontWeight.Medium,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis
            )
            Spacer(Modifier.width(8.dp))
            Text(
                text = "· $total trovati",
                color = TextSecondary,
                fontSize = 13.sp
            )
        }

        if (statusMessage != null) {
            Text(
                text = statusMessage,
                color = Color(0xFFF59E0B),
                fontSize = 12.sp,
                fontStyle = FontStyle.Italic,
                modifier = Modifier.padding(horizontal = 16.dp, vertical = 4.dp)
            )
        }

        Spacer(Modifier.height(8.dp))

        // Carousel orizzontale
        if (cards.isEmpty()) {
            Text(
                text = "Digita una ricerca per trovare modelli dai tuoi fornitori.",
                color = TextSecondary,
                fontSize = 14.sp,
                textAlign = TextAlign.Center,
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(32.dp)
            )
        } else {
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .horizontalScroll(rememberScrollState())
                    .padding(horizontal = 16.dp, vertical = 4.dp),
                verticalAlignment = Alignment.Top,
                horizontalArrangement = Arrangement.spacedBy(12.dp)
            ) {
                cards.forEachIndexed { index, card ->
                    ProductCardView(
                        card = card,
                        featured = index == 0,
                        onClick = { onCardClick(card) }
                    )
                }
            }

            Text(
                text = "↔ Scorre le schede · tocca per i dettagli",
                color = Color(0xFFF59E0B),
                fontSize = 12.sp,
                textAlign = TextAlign.Center,
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 16.dp, vertical = 10.dp)
            )
        }
    }
}

@Composable
private fun ProductCardView(card: ProductCard, featured: Boolean, onClick: () -> Unit) {
    Surface(
        shape = RoundedCornerShape(18.dp),
        color = if (featured) BrandNavy else SurfaceCard,
        modifier = Modifier
            .width(248.dp)
            .clip(RoundedCornerShape(18.dp))
            .clickable(onClick = onClick)
    ) {
        Column {
            // Foto grande
            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .height(150.dp)
                    .background(SurfaceMuted)
            ) {
                if (card.imageUrl.isBlank()) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.Center
                    ) {
                        Text("🧺", color = TextSecondary, fontSize = 60.sp)
                    }
                } else {
                    // Immagine reale: qui si monta con Coil (Glide/Compose).
                    // Placeholder visivo finché non si aggiunge il loader.
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.Center
                    ) {
                        Text("🧺", color = TextPrimary, fontSize = 60.sp)
                    }
                }

                // Badge "consigliata" (la più economica)
                if (featured) {
                    Box(
                        modifier = Modifier
                            .padding(8.dp)
                            .background(BrandYellow, RoundedCornerShape(6.dp))
                            .padding(horizontal = 8.dp, vertical = 3.dp)
                    ) {
                        Text(
                            text = "MIGLIORE",
                            color = Color(0xFF0D1117),
                            fontWeight = FontWeight.Bold,
                            fontSize = 10.sp
                        )
                    }
                }

                // Supplier chip
                if (card.supplier.isNotBlank()) {
                    Box(
                        modifier = Modifier
                            .align(Alignment.TopEnd)
                            .padding(8.dp)
                            .background(Color(0x88000000), RoundedCornerShape(6.dp))
                            .padding(horizontal = 8.dp, vertical = 3.dp)
                    ) {
                        Text(
                            text = card.supplier.uppercase(),
                            color = TextPrimary,
                            fontWeight = FontWeight.Medium,
                            fontSize = 10.sp
                        )
                    }
                }
            }

            // Corpo scheda
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(12.dp)
                    .padding(top = 8.dp)
            ) {
                Text(
                    text = card.name,
                    color = TextPrimary,
                    fontSize = 14.sp,
                    fontWeight = FontWeight.Medium,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                    lineHeight = 18.sp,
                    modifier = Modifier.fillMaxWidth()
                )

                // Attributi
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(top = 8.dp),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    if (card.measures.isNotBlank()) {
                        AttrPill(text = card.measures)
                    }
                    if (card.capacity.isNotBlank()) {
                        AttrPill(text = card.capacity)
                    }
                    if (card.energyClass.isNotBlank()) {
                        Box(
                            modifier = Modifier
                                .background(Color(0xFF065F46), RoundedCornerShape(20.dp))
                                .padding(horizontal = 8.dp, vertical = 3.dp)
                        ) {
                            Text(
                                text = "Classe ${card.energyClass}",
                                color = Good,
                                fontWeight = FontWeight.Bold,
                                fontSize = 11.sp
                            )
                        }
                    }
                }

                // Prezzo
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(top = 10.dp),
                    verticalAlignment = Alignment.Bottom,
                    horizontalArrangement = Arrangement.SpaceBetween
                ) {
                    Text(
                        text = formatPrice(card.grossPrice),
                        color = BrandYellow,
                        fontWeight = FontWeight.Bold,
                        fontSize = 26.sp,
                        fontFamily = FontFamily.Monospace
                    )
                    if (featured) {
                        Box(
                            modifier = Modifier
                                .background(Good, RoundedCornerShape(6.dp))
                                .padding(horizontal = 8.dp, vertical = 4.dp)
                        ) {
                            Text(
                                text = "CONSIGLIATO",
                                color = Color.White,
                                fontWeight = FontWeight.Bold,
                                fontSize = 10.sp
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun AttrPill(text: String) {
    Box(
        modifier = Modifier
            .background(SurfaceMuted, RoundedCornerShape(20.dp))
            .padding(horizontal = 8.dp, vertical = 3.dp)
    ) {
        Text(
            text = text,
            color = TextSecondary,
            fontSize = 11.sp
        )
    }
}

/** Formatta il prezzo de vendita: "488,00 €" — formato italiano, indipendente dalla locale del dispositivo. */
private fun formatPrice(value: Double): String {
    if (value <= 0.0) return "—"
    val formatted = String.format(java.util.Locale.ITALY, "%,.2f", value)
    return "$formatted €"
}

/**
 * Schede prodotto compatte per la Modalità Coach: layout in colonna, adatte al
 * flusso di chat. La scheda più economica (index 0, già ordinato dal gateway
 * per prezzo crescente) è evidenziata come "MIGLIORE".
 *
 * Le schede arrivano INIULATE da `search.results` tramite [productCardController]
 * (aggregate, con tutti i dati inclusi i nomi dei fornitori — utili all'utente).
 * La frase vocale, invece, non dice mai questi nomi.
 */
@Composable
fun CoachProductCards(
    cards: List<ProductCard>,
    query: String,
    total: Int,
    onCardClick: (ProductCard) -> Unit = {}
) {
    if (cards.isEmpty()) return
    Column(modifier = Modifier.fillMaxWidth().padding(vertical = 6.dp)) {
        Row(
            modifier = Modifier
                .fillMaxWidth()
                .padding(horizontal = 4.dp, vertical = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.SpaceBetween
        ) {
            Text(
                text = if (query.isBlank()) "Risultati" else query,
                color = BrandYellow,
                fontSize = 12.sp,
                fontWeight = FontWeight.Medium,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f)
            )
            Spacer(Modifier.width(8.dp))
            Text(
                text = "$total trovati",
                color = TextSecondary,
                fontSize = 11.sp
            )
        }
        cards.forEachIndexed { index, card ->
            CoachProductCard(
                card = card,
                recommended = index == 0,
                onClick = { onCardClick(card) }
            )
            if (index < cards.lastIndex) Spacer(Modifier.height(8.dp))
        }
    }
}

@Composable
private fun CoachProductCard(card: ProductCard, recommended: Boolean, onClick: () -> Unit) {
    Box(
        modifier = Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(14.dp))
            .background(if (recommended) BrandNavy else SurfaceCard)
            .clickable(onClick = onClick)
    ) {
        Row(modifier = Modifier.fillMaxWidth().padding(10.dp)) {
            // Placeholder foto (loader immagine non ancora integrato).
            Box(
                modifier = Modifier
                    .size(68.dp)
                    .background(SurfaceMuted, RoundedCornerShape(10.dp))
            ) {
                Text(
                    text = "🧺",
                    color = if (recommended) TextPrimary else TextSecondary,
                    fontSize = 30.sp,
                    modifier = Modifier.align(Alignment.Center)
                )
                if (recommended) {
                    Text(
                        text = "MIGLIORE",
                        color = Color(0xFF0D1117),
                        fontWeight = FontWeight.Bold,
                        fontSize = 9.sp,
                        modifier = Modifier
                            .padding(4.dp)
                            .align(Alignment.TopStart)
                            .background(BrandYellow, RoundedCornerShape(6.dp))
                            .padding(horizontal = 6.dp, vertical = 2.dp)
                    )
                }
            }
            Spacer(Modifier.width(10.dp))
            // Corpo: nome, attributi, prezzo.
            Column(modifier = Modifier.weight(1f)) {
                Text(
                    text = card.name,
                    color = TextPrimary,
                    fontSize = 13.sp,
                    fontWeight = FontWeight.Medium,
                    maxLines = 2,
                    overflow = TextOverflow.Ellipsis,
                    lineHeight = 16.sp
                )
                val attrs = listOfNotNull(card.measures.ifBlank { null }, card.capacity.ifBlank { null })
                if (attrs.isNotEmpty()) {
                    Row(
                        modifier = Modifier.fillMaxWidth().padding(top = 6.dp),
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                        verticalAlignment = Alignment.CenterVertically
                    ) {
                        attrs.forEach { AttrPill(text = it) }
                        if (card.energyClass.isNotBlank()) {
                            Box(
                                modifier = Modifier
                                    .background(Color(0xFF065F46), RoundedCornerShape(20.dp))
                                    .padding(horizontal = 6.dp, vertical = 2.dp)
                            ) {
                                Text(
                                    text = "Classe ${card.energyClass}",
                                    color = Good,
                                    fontWeight = FontWeight.Bold,
                                    fontSize = 10.sp
                                )
                            }
                        }
                    }
                }
                Row(
                    modifier = Modifier.fillMaxWidth().padding(top = 8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.SpaceBetween
                ) {
                    Text(
                        text = formatPrice(card.grossPrice),
                        color = BrandYellow,
                        fontWeight = FontWeight.Bold,
                        fontSize = 18.sp,
                        fontFamily = FontFamily.Monospace
                    )
                    if (card.supplier.isNotBlank()) {
                        Text(
                            text = card.supplier.uppercase(),
                            color = TextSecondary,
                            fontSize = 10.sp,
                            fontWeight = FontWeight.Medium,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis
                        )
                    }
                }
            }
        }
    }
}
