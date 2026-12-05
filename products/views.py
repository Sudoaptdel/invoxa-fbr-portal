from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.shortcuts import get_object_or_404, redirect, render

from companies.models import Company
from unit_conversion import DEFAULT_KG_PER_MAN

from .forms import UOM_SUGGESTIONS, ProductForm
from .models import Product


@login_required
def product_list(request):
    company = get_object_or_404(Company, owner=request.user)
    query = request.GET.get("q", "").strip()
    products = Product.objects.filter(company=company)
    if query:
        products = products.filter(item_name__icontains=query) | products.filter(
            item_code__icontains=query
        )
    page = Paginator(products.distinct(), 10).get_page(request.GET.get("page"))
    return render(request, "products/list.html", {"page": page, "query": query})


@login_required
def product_create(request):
    company = get_object_or_404(Company, owner=request.user)
    if request.method == "POST":
        form = ProductForm(request.POST)
        if form.is_valid():
            product = form.save(commit=False)
            product.company = company
            product.save()
            return redirect("products:list")
    else:
        form = ProductForm()
    return render(
        request,
        "products/form.html",
        {
            "form": form,
            "uom_suggestions": UOM_SUGGESTIONS,
            "default_kg_per_man": DEFAULT_KG_PER_MAN,
        },
    )


@login_required
def product_update(request, pk):
    company = get_object_or_404(Company, owner=request.user)
    product = get_object_or_404(Product, pk=pk, company=company)
    form = ProductForm(request.POST or None, instance=product)
    if request.method == "POST" and form.is_valid():
        form.save()
        return redirect("products:list")
    return render(
        request,
        "products/form.html",
        {
            "form": form,
            "product": product,
            "uom_suggestions": UOM_SUGGESTIONS,
            "default_kg_per_man": DEFAULT_KG_PER_MAN,
        },
    )


@login_required
def product_delete(request, pk):
    company = get_object_or_404(Company, owner=request.user)
    product = get_object_or_404(Product, pk=pk, company=company)
    if request.method == "POST":
        product.delete()
        return redirect("products:list")
    return render(request, "products/confirm_delete.html", {"product": product})
